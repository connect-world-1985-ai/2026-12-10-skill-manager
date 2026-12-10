"""list (live scan, read-only) and check (upgrade check against the records).

Decision 17: skills a CLI installed itself are scanned live and treated like
any other. Labels: recorded (has a valid .skill-manager.json), unrecorded
(installed by a CLI or by hand), product-managed (skills-cursor,
.claude/skills/synced/<org>/<skill>, .codex/skills/.system), link (never managed).
Check (R-6, D-M2): compare the folder tree oid at the pin with the folder at
the current default-branch HEAD; never flag an update only because HEAD moved;
only last_checked_at (and last_check_result) is written.
"""
import os

from . import paths as P
from . import record as R
from . import util


def _skill_info(path):
    md = os.path.join(path, "SKILL.md")
    info = {"has_skill_md": os.path.isfile(md)}
    if info["has_skill_md"]:
        try:
            with open(md, "rb") as fh:
                fm, ok = util.parse_frontmatter(fh.read(65536).decode("utf-8", "replace"))
            info["frontmatter_name"] = fm.get("name") if isinstance(fm.get("name"), str) else None
            info["frontmatter_ok"] = ok
        except OSError:
            info["frontmatter_ok"] = False
    return info


def _entry(cli, name, path, label, **extra):
    e = {"cli": cli, "name": name, "path": path, "label": label}
    e.update(extra)
    return e


def _scan_product(cli, base, nested=False):
    out = []
    if not os.path.isdir(base):
        return out
    for child in sorted(os.listdir(base)):
        p = os.path.join(base, child)
        if not os.path.isdir(p):
            continue
        if nested and not os.path.isfile(os.path.join(p, "SKILL.md")):
            for sub in sorted(os.listdir(p)):
                sp = os.path.join(p, sub)
                if os.path.isdir(sp):
                    out.append(_entry(cli, sub, sp, "product-managed", group=child, **_skill_info(sp)))
            continue
        out.append(_entry(cli, child, p, "product-managed", **_skill_info(p)))
    return out


def list_skills(clis, home):
    entries, notes = [], []
    for cli in clis:
        root = str(P.skill_root(cli, home))
        cfg = str(P.config_dir(cli, home))
        for sib in P.PRODUCT_SIBLINGS[cli]:
            entries += _scan_product(cli, os.path.join(cfg, sib))
        if not os.path.isdir(root):
            notes.append("%s: %s does not exist (no skills there)" % (P.CLI_LABEL[cli], root))
            continue
        for child in sorted(os.listdir(root)):
            p = os.path.join(root, child)
            if child in P.PRODUCT_CHILDREN[cli]:
                if child == ".trash":
                    notes.append("%s: %s is the product's trash (not active skills; not listed)" % (P.CLI_LABEL[cli], p))
                    continue
                entries += _scan_product(cli, p, nested=(child == "synced"))
                continue
            if P.is_link_or_junction(p):
                entries.append(_entry(cli, child, p, "link", target=os.path.realpath(p)))
                continue
            if not os.path.isdir(p):
                continue
            if child.startswith("."):
                notes.append("%s: hidden folder %s not listed" % (P.CLI_LABEL[cli], p))
                continue
            info = _skill_info(p)
            rec, prob = R.read(p)
            if rec:
                entries.append(_entry(cli, child, p, "recorded", source_url=rec["source_url"],
                                      repo=rec["repo_full_name"], folder_path=rec["folder_path"],
                                      pinned_commit=rec["pinned_commit"], installed_at=rec["installed_at"],
                                      last_checked_at=rec["last_checked_at"],
                                      last_check_result=rec.get("last_check_result"), **info))
            else:
                e = _entry(cli, child, p, "unrecorded", **info)
                if prob:
                    e["record_problem"] = prob
                entries.append(e)
            if info.get("frontmatter_name") and info["frontmatter_name"] != child:
                entries[-1]["warning"] = "SKILL.md name '%s' differs from the folder name" % info["frontmatter_name"]
    return {"schema": "skill-manager/list/1", "home": home, "entries": entries, "notes": notes}


def _check_query(recs):
    var_defs, parts, variables = [], [], {}
    for i, rec in enumerate(recs):
        o, n = rec["repo_full_name"].split("/", 1)
        var_defs += ["$o%d:String!" % i, "$n%d:String!" % i, "$e%d:String!" % i]
        variables.update({"o%d" % i: o, "n%d" % i: n, "e%d" % i: "HEAD:%s" % rec["folder_path"]})
        parts.append("r%d:repository(owner:$o%d,name:$n%d){nameWithOwner databaseId isArchived "
                     "defaultBranchRef{name target{oid ... on Commit{tree{oid}}}} f:object(expression:$e%d){__typename oid}}"
                     % (i, i, i, i))
    return "# sm:check\nquery(%s){rateLimit{cost remaining} %s}" % (",".join(var_defs), " ".join(parts)), variables


def evaluate(rec, v):
    """Pure decision for one record given the GraphQL answer (or None)."""
    if not v:
        return {"status": "repo-not-found", "message": "the repository is gone, renamed beyond reach, or private"}
    out = {"repo_now": v.get("nameWithOwner"), "archived_now": bool(v.get("isArchived"))}
    if v.get("databaseId") is not None and rec.get("repo_id") and v["databaseId"] != rec["repo_id"]:
        out.update(status="repo-identity-changed",
                   message="the name now points to a different repository; not treated as an update")
        return out
    target = ((v.get("defaultBranchRef") or {}).get("target") or {})
    head = target.get("oid")
    out["head_now"] = head
    if rec["folder_path"]:
        f = v.get("f")
        now_oid = f.get("oid") if f and f.get("__typename") == "Tree" else None
    else:
        now_oid = (target.get("tree") or {}).get("oid")
    if not now_oid:
        out.update(status="folder-gone-upstream", message="the skill folder no longer exists on the default branch")
        return out
    out["folder_tree_oid_now"] = now_oid
    if (v.get("nameWithOwner") or "").lower() != rec["repo_full_name"].lower():
        out["renamed_to"] = v.get("nameWithOwner")
    if now_oid == rec["folder_tree_oid"]:
        out["status"] = "up-to-date"
        out["head_moved"] = bool(head and head != rec["pinned_commit"])
        out["message"] = ("up to date (the repository has newer commits that do not change this skill)"
                          if out["head_moved"] else "up to date")
    else:
        out.update(status="update-available", message="a newer version of this skill folder exists")
    return out


def check(ctx, clis, home, name=None):
    listing = list_skills(clis, home)
    results, todo = [], []
    for e in listing["entries"]:
        if name and e["name"] != name:
            continue
        if e["label"] == "recorded":
            rec, _ = R.read(e["path"])
            if rec:
                todo.append((e, rec))
                continue
        if e["label"] == "product-managed":
            results.append({"cli": e["cli"], "name": e["name"], "path": e["path"], "status": "product-managed",
                            "message": "managed by the product; not checked"})
        elif e["label"] in ("unrecorded", "link"):
            results.append({"cli": e["cli"], "name": e["name"], "path": e["path"], "status": "no-record",
                            "message": "no source record, cannot check"})
    for i in range(0, len(todo), 25):
        chunk = todo[i:i + 25]
        q, variables = _check_query([r for _, r in chunk])
        data, _ = ctx.client.graphql(q, variables)
        now = util.now_iso(ctx.clock)
        for j, (e, rec) in enumerate(chunk):
            res = evaluate(rec, data.get("r%d" % j))
            res.update(cli=e["cli"], name=e["name"], path=e["path"], repo=rec["repo_full_name"],
                       pinned_commit=rec["pinned_commit"])
            rec2 = dict(rec)
            rec2["last_checked_at"] = now
            rec2["last_check_result"] = res["status"]
            R.write(e["path"], rec2)
            ctx.state.log("record-update", path=R.path_in(e["path"]),
                          detail={"field": "last_checked_at", "result": res["status"]})
            res["last_checked_at"] = now
            results.append(res)
    order = {"update-available": 0, "folder-gone-upstream": 1, "repo-not-found": 1, "repo-identity-changed": 1,
             "up-to-date": 2, "no-record": 3, "product-managed": 4}
    results.sort(key=lambda r: (order.get(r["status"], 5), r["cli"], r["name"]))
    return {"schema": "skill-manager/check/1", "results": results, "notes": listing["notes"]}
