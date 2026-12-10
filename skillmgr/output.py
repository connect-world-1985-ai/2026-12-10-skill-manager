"""Output: spoken lines (design section 9 with decision 22), tables, JSON.

Spoken rules: one sentence per result, at most 5; no symbols; stars rounded
(>= 10k whole thousands, 1k-10k one decimal, < 1k exact); folder-level date
as "Month D, YYYY"; related rows say "related, not an exact name match";
archived rows say so; closing line fixed. The "found by" lane appears only in
JSON (D-M1).
"""
import datetime
import json
import re

from . import util

CLOSING_LINE = ("Say a number to install it at its current version, say more for the next five, "
                "or paste a GitHub address.")
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


def spoken_number(n):
    n = int(n or 0)
    if n >= 10000:
        return "%d thousand" % int(round(n / 1000.0))
    if n >= 1000:
        v = round(n / 1000.0, 1)
        if v >= 10:
            return "10 thousand"
        s = ("%.1f" % v).rstrip("0").rstrip(".")
        return "%s thousand" % s
    return str(n)


def spoken_date(iso):
    ts = util.parse_iso(iso)
    if ts is None:
        return None
    d = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc)
    return "%s %d, %d" % (MONTHS[d.month - 1], d.day, d.year)


def speakable(text):
    """Read - _ / . @ as spaces and drop other symbols."""
    t = re.sub(r"[-_/.@:]+", " ", text or "")
    t = re.sub(r"[^\w\s]", " ", t, flags=re.UNICODE)
    return re.sub(r"\s+", " ", t).strip()


def display_name(row):
    seg = row["folder"].split("/")[-1] if row["folder"] else row["repo"].split("/")[-1]
    return seg


def spoken_line(i, row):
    owner, repo = row["repo"].split("/", 1)
    parts = ["Number %d: %s" % (i, speakable(display_name(row)))]
    if row.get("tier") == 2:
        parts.append("related, not an exact name match")
    parts.append("from %s, %s" % (speakable(owner), speakable(repo)))
    stars = int(row.get("stars") or 0)
    parts.append("%s %s" % (spoken_number(stars), "star" if stars == 1 else "stars"))
    when = spoken_date(row.get("folder_date") or row.get("pushed_at"))
    if when:
        parts.append("last changed %s" % when)
    if row.get("archived"):
        parts.append("warning, the repository is archived")
    more = int(row.get("more_in_repo") or 0)
    if more:
        parts.append("with %d other matching %s in the same repository" % (more, "skill" if more == 1 else "skills"))
    return ", ".join(parts) + "."


def spoken(rows, start, meta, total):
    if not rows:
        if start == 0:
            return ("I found no skills named %s on GitHub. Try another word, or paste a GitHub address."
                    % speakable(meta.get("slug", "")))
        return "There are no more results. " + "Say a number to install one, or paste a GitHub address."
    lines = []
    if meta.get("incomplete"):
        lines.append("GitHub slowed me down, so results may be incomplete.")
    lines += [spoken_line(start + i + 1, r) for i, r in enumerate(rows[:5])]
    lines.append(CLOSING_LINE)
    return "\n".join(lines)


def short_stars(n):
    n = int(n or 0)
    if n >= 1000:
        return ("%.1fk" % (n / 1000.0))
    return str(n)


def table(rows, start):
    head = ["#", "Skill", "Repo", "Stars", "Forks", "Folder updated", "Match", "+More", "Verified org", "Flags"]
    out = [head]
    for i, r in enumerate(rows):
        flags = []
        if r.get("archived"):
            flags.append("ARCHIVED")
        if r.get("name") and r["name"] != display_name(r):
            flags.append("name=%s" % r["name"])
        if r.get("frontmatter_ok") is False:
            flags.append("frontmatter problem")
        if (r.get("copies") or 1) > 1:
            flags.append("copies=%d" % r["copies"])
        verified = r.get("verified_org")
        out.append([str(start + i + 1), display_name(r), r["repo"] + ("" if not r["folder"] else " :: " + r["folder"]),
                    short_stars(r.get("stars")), str(r.get("forks") or 0),
                    (r.get("folder_date") or r.get("pushed_at") or "")[:10],
                    "exact" if r.get("tier") == 1 else "related",
                    ("+%d" % r["more_in_repo"]) if r.get("more_in_repo") else "",
                    "yes" if verified else ("no" if verified is False else "n/a"), ", ".join(flags)])
    return render_table(out)


def render_table(rows):
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    lines = []
    for n, r in enumerate(rows):
        lines.append(" | ".join(str(c).ljust(widths[i]) for i, c in enumerate(r)).rstrip())
        if n == 0:
            lines.append("-+-".join("-" * w for w in widths))
    return "\n".join(lines)


def row_json(i, r):
    return {
        "number": i, "skill": display_name(r), "repo": r["repo"], "folder": r["folder"],
        "match": "exact" if r.get("tier") == 1 else "related", "stars": int(r.get("stars") or 0),
        "forks": int(r.get("forks") or 0), "folder_updated": r.get("folder_date"), "repo_pushed": r.get("pushed_at"),
        "more_in_repo": int(r.get("more_in_repo") or 0), "archived": bool(r.get("archived")),
        "verified_org": r.get("verified_org"), "name": r.get("name"), "description": r.get("description"),
        "frontmatter_ok": r.get("frontmatter_ok"), "copies": int(r.get("copies") or 1),
        "topics": r.get("topics") or [], "found_by": sorted(r.get("lanes") or []),
        "url": "https://github.com/%s%s" % (r["repo"], ("/tree/HEAD/" + r["folder"]) if r["folder"] else ""),
    }


def search_json(rows, start, meta, total, api_calls):
    return {
        "schema": "skill-manager/search/1", "query": meta.get("query"), "slug": meta.get("slug"),
        "page_start": start + 1, "total_results": total, "rows": [row_json(start + i + 1, r) for i, r in enumerate(rows)],
        "has_more": start + len(rows) < total, "incomplete": bool(meta.get("incomplete")),
        "unavailable_candidates": int(meta.get("unavailable") or 0), "api_calls": api_calls,
        "spoken": spoken(rows, start, meta, total), "closing_line": CLOSING_LINE,
    }


# --------------------------------------------------------------- JSON schemas (UT-21)

SCHEMAS = {
    "skill-manager/search/1": {
        "query": (str, type(None)), "slug": str, "page_start": int, "total_results": int, "rows": list,
        "has_more": bool, "incomplete": bool, "unavailable_candidates": int, "api_calls": dict, "spoken": str,
        "closing_line": str,
    },
    "search-row": {
        "number": int, "skill": str, "repo": str, "folder": str, "match": str, "stars": int, "forks": int,
        "more_in_repo": int, "archived": bool, "copies": int, "topics": list, "found_by": list, "url": str,
    },
    "skill-manager/install/1": {
        "skill": str, "repo": str, "folder_path": str, "pinned_commit": str, "folder_tree_oid": str,
        "source_url": str, "archived": bool, "files": int, "bytes": int, "installed": list, "warnings": list,
        "readme_hints": list,
    },
    "skill-manager/list/1": {"home": str, "entries": list, "notes": list},
    "list-entry": {"cli": str, "name": str, "path": str, "label": str},
    "skill-manager/check/1": {"results": list, "notes": list},
    "check-result": {"cli": str, "name": str, "path": str, "status": str, "message": str},
    "skill-manager/uninstall/1": {"cli": str, "name": str, "path": str, "trash_path": str, "recorded": bool,
                                  "dry_run": bool, "done": bool, "message": str},
    "skill-manager/error/1": {"error": str, "kind": str, "exit_code": int},
}
ENUMS = {
    ("search-row", "match"): {"exact", "related"},
    ("list-entry", "label"): {"recorded", "unrecorded", "product-managed", "link"},
    ("check-result", "status"): {"up-to-date", "update-available", "folder-gone-upstream", "repo-not-found",
                                 "repo-identity-changed", "no-record", "product-managed"},
}
CHILDREN = {"skill-manager/search/1": ("rows", "search-row"), "skill-manager/list/1": ("entries", "list-entry"),
            "skill-manager/check/1": ("results", "check-result")}


def validate(obj, schema=None):
    """Return a list of problems (empty = valid)."""
    schema = schema or (obj or {}).get("schema")
    spec = SCHEMAS.get(schema)
    if spec is None:
        return ["unknown schema %r" % schema]
    probs = []
    for k, t in spec.items():
        if k not in obj:
            probs.append("%s: missing %s" % (schema, k))
            continue
        if isinstance(obj[k], bool) and t is int:
            probs.append("%s: %s should be int" % (schema, k))
        elif not isinstance(obj[k], t):
            probs.append("%s: %s has type %s" % (schema, k, type(obj[k]).__name__))
        enum = ENUMS.get((schema, k))
        if enum and obj.get(k) not in enum:
            probs.append("%s: %s=%r not allowed" % (schema, k, obj.get(k)))
    if schema in CHILDREN:
        field, child = CHILDREN[schema]
        for item in obj.get(field) or []:
            probs += validate(item, child)
    return probs


def dumps(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False)
