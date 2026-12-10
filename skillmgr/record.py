"""`.skill-manager.json`: the install record inside each installed skill folder.

Decision 14 fields: source_url, pinned_commit, installed_at, last_checked_at.
D-M2 extras: repo_id, repo_full_name, folder_path, folder_tree_oid, skill_name
(plus a few descriptive fields). Written atomically (temp file + os.replace).
"""
import os

from .paths import RECORD_FILE
from . import util

SCHEMA = "skill-manager/record/1"
REQUIRED = {
    "schema": str, "source_url": str, "pinned_commit": str, "installed_at": str, "last_checked_at": str,
    "repo_id": int, "repo_full_name": str, "folder_path": str, "folder_tree_oid": str, "skill_name": str,
}
OPTIONAL = {
    "cli": str, "default_branch": str, "ref": str, "ref_kind": str, "frontmatter_name": str,
    "archived_at_install": bool, "files": int, "bytes": int, "tool_version": str, "replaced_at": str,
    "last_check_result": str, "selected_by": str,
}


def make(**kw):
    rec = {"schema": SCHEMA}
    rec.update(kw)
    return rec


def problems(rec):
    """Schema problems of a record (empty list = valid)."""
    out = []
    if not isinstance(rec, dict):
        return ["not a JSON object"]
    for k, t in REQUIRED.items():
        if k not in rec:
            out.append("missing %s" % k)
        elif not isinstance(rec[k], t) or isinstance(rec[k], bool) and t is int:
            out.append("%s has the wrong type" % k)
    if rec.get("schema") not in (None, SCHEMA) and "schema" in rec:
        out.append("unknown schema %r" % rec.get("schema"))
    pc = rec.get("pinned_commit")
    if isinstance(pc, str) and (len(pc) != 40 or any(c not in "0123456789abcdef" for c in pc)):
        out.append("pinned_commit is not a full 40-character SHA")
    for k, t in OPTIONAL.items():
        if k in rec and rec[k] is not None and not isinstance(rec[k], t):
            out.append("%s has the wrong type" % k)
    return out


def path_in(folder):
    return os.path.join(folder, RECORD_FILE)


def read(folder):
    """(record or None, problem or None)."""
    p = path_in(folder)
    if not os.path.isfile(p) or os.path.islink(p):
        return None, None
    rec = util.read_json(p)
    if rec is None:
        return None, "record file is not valid JSON"
    probs = problems(rec)
    if probs:
        return None, "; ".join(probs)
    return rec, None


def write(folder, rec):
    probs = problems(rec)
    if probs:
        raise ValueError("invalid record: %s" % "; ".join(probs))
    util.atomic_write_json(path_in(folder), rec)
