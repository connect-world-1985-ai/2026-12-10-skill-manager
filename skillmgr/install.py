"""Install: resolve -> pin -> list folder -> safety checks -> download with git
blob SHA-1 verification -> temp dir -> move -> write `.skill-manager.json`.

Decision 11: the skill folder is copied at a pinned commit; READMEs are only
read for hints, and nothing from a skill is ever executed.
Decision 23: a search selection pins the default-branch HEAD at selection.
Decision 24: an archived repo needs --confirm-archived (after Raymond confirms).
D-M3: --replace swaps a recorded skill for a newer pin and needs --yes-raymond.
"""
import base64
import os
import re
import shutil
import sys
import time

from . import VERSION
from . import paths as P
from . import record as R
from . import urls
from . import util
from .errors import IntegrityError, NeedsChoice, NotFound, Refused, UsageError

MAX_BYTES = 5 * 1024 * 1024
MAX_FILES = 500
MAX_WALK_DEPTH = 25
HINT_WORDS = re.compile(r"(pip install|npm install|pnpm |yarn add|brew install|apt(-get)? install|requires?|"
                        r"dependenc|prerequisite|install)", re.I)


# ------------------------------------------------------------ listing

def _entries_from_tree(tj):
    return [{"path": t["path"], "mode": t.get("mode"), "type": t.get("type"), "sha": t.get("sha"),
             "size": t.get("size")} for t in tj.get("tree", [])]


def walk_tree(client, full, tree_sha, prefix="", depth=0, budget=None):
    """Non-recursive fallback when a recursive listing is truncated."""
    budget = budget if budget is not None else [MAX_FILES * 4]
    if depth > MAX_WALK_DEPTH:
        raise Refused("The skill folder is nested too deeply to copy safely.")
    tj = client.rest("repos/%s/git/trees/%s" % (full, tree_sha)).json() or {}
    out = []
    for t in tj.get("tree", []):
        budget[0] -= 1
        if budget[0] < 0:
            raise Refused("The skill folder has too many files to copy safely.")
        path = (prefix + "/" + t["path"]) if prefix else t["path"]
        out.append({"path": path, "mode": t.get("mode"), "type": t.get("type"), "sha": t.get("sha"),
                    "size": t.get("size")})
        if t.get("type") == "tree":
            out += walk_tree(client, full, t["sha"], path, depth + 1, budget)
    return out


def list_folder(client, full, pin, folder):
    """(folder_tree_oid, entries relative to folder). 1 GraphQL + 1 core call
    (root folder: 1 core call)."""
    if folder:
        oid, _ = urls.folder_tree_oid(client, full, pin, folder)
        tj = client.rest("repos/%s/git/trees/%s?recursive=1" % (full, oid)).json() or {}
    else:
        tj = client.rest("repos/%s/git/trees/%s?recursive=1" % (full, pin)).json() or {}
        oid = tj.get("sha")
    if tj.get("truncated"):
        entries = walk_tree(client, full, oid)
    else:
        entries = _entries_from_tree(tj)
    return oid, entries


def skill_dirs(entries):
    dirs = set()
    for e in entries:
        if e["type"] == "blob" and e["path"].split("/")[-1] == "SKILL.md":
            dirs.add(e["path"].rsplit("/", 1)[0] if "/" in e["path"] else "")
    return sorted(dirs)


def choose_skill(entries, folder, skill_opt=None):
    """Pick the skill folder (relative to `folder`). Several -> ask, never guess."""
    dirs = skill_dirs(entries)
    if not dirs:
        raise NotFound("There is no SKILL.md under %s at that commit." % (folder or "the repository root"))
    if skill_opt:
        want = skill_opt.strip().strip("/")
        if folder and want.startswith(folder + "/"):
            want = want[len(folder) + 1:]
        if want in dirs:
            return want
        last = [d for d in dirs if d.split("/")[-1] == want]
        if len(last) == 1:
            return last[0]
        raise NeedsChoice("No single skill folder matches '%s'. Choices: %s" % (skill_opt, ", ".join(
            _full(folder, d) for d in dirs[:30])), {"choices": [_full(folder, d) for d in dirs]})
    if "" in dirs:
        return ""
    if len(dirs) == 1:
        return dirs[0]
    raise NeedsChoice("That address holds %d skills. Say which one (pass --skill <folder>): %s"
                      % (len(dirs), ", ".join(_full(folder, d) for d in dirs[:30])),
                      {"choices": [_full(folder, d) for d in dirs]})


def _full(folder, sub):
    if folder and sub:
        return folder + "/" + sub
    return folder or sub or "(repo root)"


def sub_entries(entries, sub):
    if not sub:
        return list(entries), None
    pre = sub + "/"
    out = []
    oid = None
    for e in entries:
        if e["path"] == sub and e["type"] == "tree":
            oid = e["sha"]
        elif e["path"].startswith(pre):
            d = dict(e)
            d["path"] = e["path"][len(pre):]
            out.append(d)
    return out, oid


# ------------------------------------------------------------ safety plan

def plan_files(entries, allow_large=False):
    """Safety rules (plan 2.4). Any unsafe path refuses the whole install."""
    files, warnings = [], []
    for e in entries:
        t = e.get("type")
        mode = str(e.get("mode") or "")
        if t == "tree":
            prob = P.rel_path_problem(e["path"])
            if prob:
                raise Refused("Unsafe folder in the skill: '%s' (%s). Nothing was installed." % (e["path"], prob))
            continue
        if t == "commit" or mode == "160000":
            warnings.append("skipped submodule %s" % e["path"])
            continue
        if t != "blob":
            warnings.append("skipped unknown entry %s" % e["path"])
            continue
        prob = P.rel_path_problem(e["path"])
        if prob:
            raise Refused("Unsafe file in the skill: '%s' (%s). Nothing was installed." % (e["path"], prob))
        if e["path"] == P.RECORD_FILE:
            warnings.append("skipped the repository's own %s (the tool writes its own record)" % P.RECORD_FILE)
            continue
        f = {"path": e["path"], "sha": e["sha"], "size": int(e.get("size") or 0),
             "exec": mode == "100755", "symlink": mode == "120000"}
        if f["symlink"]:
            warnings.append("symlink %s copied as a plain text file (never followed)" % e["path"])
        files.append(f)
    clashes = P.case_collisions([f["path"] for f in files])
    if clashes:
        raise Refused("The skill has files whose names differ only by case (%s vs %s); that breaks on Windows. "
                      "Nothing was installed." % clashes[0])
    if not any(f["path"] == "SKILL.md" for f in files):
        raise NotFound("The chosen folder has no SKILL.md at its top.")
    total = sum(f["size"] for f in files)
    if not allow_large and (len(files) > MAX_FILES or total > MAX_BYTES):
        raise Refused("The skill is large (%d files, %.1f MB; limits %d files, %d MB). Ask Raymond, then add "
                      "--allow-large." % (len(files), total / 1048576.0, MAX_FILES, MAX_BYTES // 1048576))
    return files, warnings, total


# ------------------------------------------------------------ download

def download(client, full, pin, repo_folder, files, dest_dir, platform=None):
    """Fetch every file at the pinned commit into dest_dir and verify its blob SHA."""
    methods = {}
    for f in files:
        repo_path = (repo_folder + "/" + f["path"]) if repo_folder else f["path"]
        data, how = client.file_bytes(full, pin, repo_path, f["sha"])
        if util.git_blob_sha1(data) != f["sha"] and how == "raw":
            resp = client.rest("repos/%s/git/blobs/%s" % (full, f["sha"]))
            d = resp.json() or {}
            data = base64.b64decode(d.get("content", "")) if d.get("encoding") == "base64" else b""
            how = "blobs-api"
        if util.git_blob_sha1(data) != f["sha"]:
            raise IntegrityError("File %s did not match its git checksum. Nothing was installed." % f["path"])
        methods[how] = methods.get(how, 0) + 1
        target = P.join_safe(dest_dir, f["path"], platform)
        os.makedirs(os.path.dirname(str(target)), exist_ok=True)
        with open(str(target), "wb") as fh:
            fh.write(data)
        set_mode(str(target), f["exec"])
    return methods


def set_mode(path, executable):
    if P.is_windows():
        return
    os.chmod(path, 0o755 if executable else 0o644)


def copy_tree_plain(src, dst):
    """Real copies only: files are copied byte for byte, links are never created."""
    os.makedirs(dst, exist_ok=False)
    for dirpath, dirnames, filenames in os.walk(src):
        rel = os.path.relpath(dirpath, src)
        target_dir = dst if rel == "." else os.path.join(dst, rel)
        os.makedirs(target_dir, exist_ok=True)
        for name in filenames:
            s = os.path.join(dirpath, name)
            if os.path.islink(s):
                raise Refused("Unexpected link in the staging folder; nothing was installed.")
            shutil.copyfile(s, os.path.join(target_dir, name))
            shutil.copymode(s, os.path.join(target_dir, name))


def no_links_under(folder):
    for dirpath, dirnames, filenames in os.walk(folder):
        for n in dirnames + filenames:
            if P.is_link_or_junction(os.path.join(dirpath, n)):
                return False
    return True


def readme_hints(files, staged_dir, limit=5):
    hints = []
    for f in files:
        if f["path"].split("/")[-1].lower().startswith("readme"):
            try:
                with open(os.path.join(staged_dir, *f["path"].split("/")), "r", encoding="utf-8", errors="replace") as fh:
                    for ln in fh:
                        s = ln.strip()
                        if s and HINT_WORDS.search(s) and len(hints) < limit:
                            hints.append(s[:200])
            except OSError:
                pass
    return hints


# ------------------------------------------------------------ main flow

def trash_dir(state, clock=None):
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(clock() if clock else None))
    return os.path.join(state.path, "trash", "%s-%d" % (stamp, os.getpid()))


def move_folder(src, dst, state, action, extra=None):
    """Rename; if the trash or staging is on another drive, copy then remove
    our own source copy (never a link). `extra` adds fields to the log detail."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.rename(src, dst)
        state.log(action, path=dst, detail=dict({"from": src, "how": "rename"}, **(extra or {})))
    except OSError:
        copy_tree_plain(src, dst)
        state.log(action, path=dst, detail=dict({"from": src, "how": "copy"}, **(extra or {})))
        shutil.rmtree(src)
        state.log("delete-own-staging", path=src)


def check_cli_roots(clis, home, test_root, platform=None):
    roots = {}
    for cli in clis:
        root = str(P.skill_root(cli, home, platform))
        cfg = str(P.config_dir(cli, home, platform))
        if not test_root and not os.path.isdir(cfg):
            raise Refused("%s does not seem to be set up on this computer (%s is missing). Nothing was installed."
                          % (P.CLI_LABEL[cli], cfg))
        for p in (cfg, root):
            if os.path.lexists(p) and P.is_link_or_junction(p):
                raise Refused("%s is a link; I only write into real folders. Nothing was installed." % p)
        roots[cli] = root
    return roots


def resolve_source(ctx, url=None, result=None):
    client, state = ctx.client, ctx.state
    if (url is None) == (result is None):
        raise UsageError("Give either --url <GitHub address> or --result <number from the last search>.")
    if result is not None:
        from . import search as S
        last = S.load_last(state)
        if not last:
            raise UsageError("There is no recent search to pick from. Search first, or paste a GitHub address.")
        rows = last.get("rows", [])
        shown = int(last.get("shown_upto", 0))
        if result < 1 or result > len(rows):
            raise UsageError("Number %d is not in the last search (it had %d results)." % (result, len(rows)))
        if result > shown:
            raise UsageError("Number %d has not been shown yet; say more first." % result)
        row = rows[result - 1]
        pin = urls.pin_default_head(client, row["repo"])
        src = {"repo": pin["repo"], "repo_id": pin["repo_id"], "archived": pin["archived"],
               "default_branch": pin["default_branch"], "pin": pin["pin"], "folder": row["folder"],
               "ref": pin["default_branch"], "ref_kind": "default branch HEAD at selection",
               "source_url": "https://github.com/%s/tree/%s/%s" % (pin["repo"], pin["default_branch"], row["folder"])
               if row["folder"] else "https://github.com/%s" % pin["repo"],
               "notes": [], "selected_by": "search result %d for '%s'" % (result, last.get("query"))}
        if pin["repo"].lower() != row["repo"].lower():
            src["notes"].append("renamed to %s" % pin["repo"])
        return src
    parsed = urls.parse_github_url(url)
    src = urls.resolve(client, parsed)
    src["selected_by"] = "url"
    return src


def install(ctx, clis, url=None, result=None, skill=None, confirm_archived=False, replace=False,
            yes_raymond=None, test_root=None, allow_large=False):
    state, client = ctx.state, ctx.client
    if yes_raymond is not None and not replace:
        raise UsageError("--yes-raymond is only used with --replace on install.")
    if replace and not (yes_raymond and len(yes_raymond.strip()) >= 2):
        raise Refused("Replacing an installed skill overwrites it, so it needs Raymond's explicit yes. "
                      "Pass his words with --yes-raymond \"...\". Nothing was changed.")
    home = test_root or ctx.home
    roots = check_cli_roots(clis, home, bool(test_root))
    src = resolve_source(ctx, url, result)
    warnings = list(src.get("notes", []))
    if src["archived"] and not confirm_archived:
        raise Refused("Warning: %s is archived (no longer maintained). Ask Raymond to confirm, then add "
                      "--confirm-archived. Nothing was installed." % src["repo"], {"archived": True, "repo": src["repo"]})
    if src["archived"]:
        warnings.append("installed from an archived repository (confirmed)")
    full, pin = src["repo"], src["pin"]
    folder_oid, entries = list_folder(client, full, pin, src["folder"])
    sub = choose_skill(entries, src["folder"], skill)
    entries, sub_oid = sub_entries(entries, sub)
    repo_folder = "/".join(x for x in (src["folder"], sub) if x)
    if sub:
        folder_oid = sub_oid or urls.folder_tree_oid(client, full, pin, repo_folder)[0]
    files, w2, total = plan_files(entries, allow_large)
    warnings += w2
    skill_name = repo_folder.split("/")[-1] if repo_folder else full.split("/")[-1]

    dests = {}
    for cli in clis:
        prob = P.skill_name_problem(skill_name, cli)
        if prob:
            raise Refused("Cannot install a skill folder named '%s': %s. Nothing was installed." % (skill_name, prob))
        dest = os.path.join(roots[cli], skill_name)
        exists = os.path.lexists(dest)
        if exists and P.is_link_or_junction(dest):
            raise Refused("%s is a link; I never replace links. Nothing was changed." % dest)
        if exists and not replace:
            raise Refused("%s already has a skill named '%s' (%s). Use check to see if it is current; replacing "
                          "it needs Raymond's yes. Nothing was changed." % (P.CLI_LABEL[cli], skill_name, dest))
        if replace:
            if not exists:
                raise Refused("There is no installed '%s' for %s to replace. Nothing was changed."
                              % (skill_name, P.CLI_LABEL[cli]))
            old, prob = R.read(dest)
            if not old:
                raise Refused("'%s' for %s has no Skill Manager record (installed by hand or by the CLI), so I "
                              "will not overwrite it. Nothing was changed." % (skill_name, P.CLI_LABEL[cli]))
            if old.get("repo_id") != src["repo_id"] or old.get("folder_path") != repo_folder:
                raise Refused("The installed '%s' for %s came from %s (%s), not from this source. Nothing was "
                              "changed." % (skill_name, P.CLI_LABEL[cli], old.get("repo_full_name"),
                                            old.get("folder_path") or "repo root"))
        dests[cli] = dest

    state.ensure()
    staging = os.path.join(state.path, "staging", "%d-%d" % (int(time.time() * 1000), os.getpid()))
    payload = os.path.join(staging, "payload")
    os.makedirs(payload)
    state.log("staging-create", path=staging)
    results = []
    try:
        methods = download(client, full, pin, repo_folder, files, payload)
        with open(os.path.join(payload, "SKILL.md"), "rb") as fh:
            fm, fm_ok = util.parse_frontmatter(fh.read().decode("utf-8", "replace"))
        fm_name = fm.get("name") if isinstance(fm.get("name"), str) else None
        if fm_name and fm_name != skill_name:
            warnings.append("SKILL.md name '%s' differs from the folder name '%s'; folder kept as is (Cursor "
                            "expects them to match)" % (fm_name, skill_name))
        if not fm_ok:
            warnings.append("SKILL.md frontmatter is missing a name or description")
        hints = readme_hints(files, payload)
        now = util.now_iso(ctx.clock)
        for cli in clis:
            per = os.path.join(staging, cli, skill_name)
            copy_tree_plain(payload, per)
            rec = R.make(source_url=src["source_url"], pinned_commit=pin, installed_at=now, last_checked_at=now,
                         repo_id=int(src["repo_id"] or 0), repo_full_name=full, folder_path=repo_folder,
                         folder_tree_oid=folder_oid, skill_name=skill_name, cli=cli,
                         default_branch=src.get("default_branch") or "", ref=src.get("ref") or "",
                         ref_kind=src.get("ref_kind") or "", frontmatter_name=fm_name or "",
                         archived_at_install=bool(src["archived"]), files=len(files), bytes=total,
                         tool_version=VERSION, selected_by=src.get("selected_by") or "")
            if replace:
                rec["replaced_at"] = now
            R.write(per, rec)
            dest = dests[cli]
            os.makedirs(roots[cli], exist_ok=True)
            trashed = None
            if replace:
                trashed = os.path.join(trash_dir(state, ctx.clock), cli, skill_name)
                move_folder(dest, trashed, state, "replace-move-old-to-trash")
            try:
                move_folder(per, dest, state, "install" if not replace else "replace-install",
                            extra={"cli": cli, "skill": skill_name, "repo": full, "folder_path": repo_folder,
                                   "pinned_commit": pin, "source_url": src["source_url"]})
            except Exception:
                if trashed and not os.path.lexists(dest):
                    move_folder(trashed, dest, state, "replace-restore-old")
                raise
            if not no_links_under(dest):
                raise Refused("A link appeared under %s; please report this." % dest)
            results.append({"cli": cli, "path": dest, "replaced": bool(replace), "old_in_trash": trashed})
    finally:
        if os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)
            state.log("delete-own-staging", path=staging)
    return {
        "schema": "skill-manager/install/1",
        "skill": skill_name, "repo": full, "repo_id": src["repo_id"], "folder_path": repo_folder,
        "pinned_commit": pin, "ref": src.get("ref"), "ref_kind": src.get("ref_kind"),
        "folder_tree_oid": folder_oid, "source_url": src["source_url"], "archived": bool(src["archived"]),
        "files": len(files), "bytes": total, "download": methods if files else {},
        "installed": results, "warnings": warnings, "readme_hints": hints,
        "frontmatter_name": fm_name, "test_root": test_root,
    }
