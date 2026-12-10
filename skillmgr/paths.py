"""Path map and path safety, for Linux and Windows.

Decisions 1, 2, 26: each CLI keeps its own real copies in its own global folder:
    Cursor      ~/.cursor/skills
    Claude Code ~/.claude/skills
    Codex       ~/.codex/skills
On Windows the home folder is %USERPROFILE%. `.agents` is never used and no
link of any kind (symlink, junction, hard link) is ever created.

Product-managed locations are never written or deleted:
    ~/.cursor/skills-cursor, ~/.claude/skills/synced, ~/.claude/skills/.trash,
    ~/.codex/skills/.system
All functions here take an explicit `platform` so the Windows rules can be
tested on Linux (PureWindowsPath) and vice versa.
"""
import os
import re
import sys
from pathlib import PurePosixPath, PureWindowsPath

from .errors import Refused, UsageError

CLIS = ("cursor", "claude", "codex")
CLI_LABEL = {"cursor": "Cursor", "claude": "Claude Code", "codex": "Codex"}
CLI_CONFIG_DIR = {"cursor": ".cursor", "claude": ".claude", "codex": ".codex"}
SKILLS_DIR = "skills"

# Children of a CLI skill root that belong to the product (never written).
PRODUCT_CHILDREN = {
    "cursor": set(),
    "claude": {"synced", ".trash"},
    "codex": {".system"},
}
# Siblings of the skill root that belong to the product (listed, never written).
PRODUCT_SIBLINGS = {"cursor": ["skills-cursor"], "claude": [], "codex": []}

WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
WINDOWS_RESERVED |= {"COM%s" % c for c in "0123456789\u00b9\u00b2\u00b3"}
WINDOWS_RESERVED |= {"LPT%s" % c for c in "0123456789\u00b9\u00b2\u00b3"}
WINDOWS_FORBIDDEN_CHARS = set('<>:"|?*\\')
RECORD_FILE = ".skill-manager.json"
WINDOWS_MAX_PATH = 259


def is_windows(platform=None):
    return (platform or sys.platform).startswith("win")


def pure(platform=None):
    return PureWindowsPath if is_windows(platform) else PurePosixPath


def home_dir(platform=None, env=None):
    """Home folder: %USERPROFILE% on Windows, $HOME elsewhere."""
    env = os.environ if env is None else env
    if is_windows(platform):
        home = env.get("USERPROFILE")
        if not home and env.get("HOMEDRIVE") and env.get("HOMEPATH"):
            home = env["HOMEDRIVE"] + env["HOMEPATH"]
    else:
        home = env.get("HOME")
    if not home:
        if (platform or sys.platform) == sys.platform:
            home = os.path.expanduser("~")
        else:
            raise UsageError("Cannot find the home folder (USERPROFILE / HOME is not set).")
    return str(pure(platform)(home))


def parse_cli_list(value, allow_many=True):
    """'cursor,codex' -> ('cursor', 'codex'). Any subset, order kept, no duplicates."""
    if not value:
        raise UsageError("Name at least one CLI: cursor, claude or codex.")
    aliases = {"claude-code": "claude", "claudecode": "claude", "cursor-cli": "cursor", "codex-cli": "codex"}
    out = []
    for raw in re.split(r"[,\s]+", value.strip()):
        if not raw:
            continue
        name = aliases.get(raw.lower(), raw.lower())
        if name == "all":
            for c in CLIS:
                if c not in out:
                    out.append(c)
            continue
        if name not in CLIS:
            raise UsageError("Unknown CLI '%s'. Use cursor, claude or codex." % raw)
        if name not in out:
            out.append(name)
    if not out:
        raise UsageError("Name at least one CLI: cursor, claude or codex.")
    if not allow_many and len(out) != 1:
        raise UsageError("Name exactly one CLI here.")
    return tuple(out)


def config_dir(cli, home, platform=None):
    return pure(platform)(home) / CLI_CONFIG_DIR[cli]


def skill_root(cli, home, platform=None):
    """The one global skill folder the tool writes to for a CLI."""
    if cli not in CLIS:
        raise UsageError("Unknown CLI '%s'." % cli)
    return config_dir(cli, home, platform) / SKILLS_DIR


def product_managed_paths(cli, home, platform=None):
    root = skill_root(cli, home, platform)
    paths = [root / c for c in sorted(PRODUCT_CHILDREN[cli])]
    paths += [config_dir(cli, home, platform) / s for s in PRODUCT_SIBLINGS[cli]]
    return paths


def path_map(home, platform=None):
    return {cli: str(skill_root(cli, home, platform)) for cli in CLIS}


def default_state_dir(home, platform=None):
    return str(pure(platform)(home) / ".skill-manager")


# ----------------------------------------------------------------- safety

def component_problem(name):
    """Why a single file/folder name is unsafe on Linux or Windows, or None.

    The same rules apply on every platform, so a skill installed on the cloud
    computer could also be installed on LAPTOP002.
    """
    if name is None or name == "":
        return "empty name"
    if name in (".", ".."):
        return "'%s' is not allowed" % name
    if "/" in name or "\\" in name:
        return "contains a path separator"
    if any(ord(ch) < 32 for ch in name) or "\x7f" in name:
        return "contains a control character"
    bad = sorted(set(name) & WINDOWS_FORBIDDEN_CHARS)
    if bad:
        return "contains a character Windows does not allow (%s)" % "".join(bad)
    if name != name.rstrip(" ."):
        return "ends with a dot or space (Windows would change the name)"
    if name != name.lstrip(" "):
        return "starts with a space"
    base = name.split(".", 1)[0].rstrip(" ").upper()
    if base in WINDOWS_RESERVED:
        return "'%s' is a reserved device name on Windows" % name
    if len(name.encode("utf-8")) > 255:
        return "name longer than 255 bytes"
    return None


def rel_path_problem(path):
    """Why a repository path inside a skill folder is unsafe, or None.

    Rejects absolute paths, drive letters, UNC paths, backslashes, `..`, `.git`
    and every component rule above.
    """
    if not path:
        return "empty path"
    if path.startswith(("/", "\\")):
        return "absolute path"
    if re.match(r"^[A-Za-z]:", path):
        return "drive letter"
    if "\\" in path:
        return "backslash in path"
    parts = path.split("/")
    for part in parts:
        if part == "..":
            return "parent folder reference '..'"
        if part.lower() == ".git":
            return "'.git' folder"
        prob = component_problem(part)
        if prob:
            return "'%s' %s" % (part, prob)
    return None


def skill_name_problem(name, cli=None):
    """Why a name cannot be an installed skill folder name, or None."""
    prob = component_problem(name)
    if prob:
        return prob
    if name.startswith("."):
        return "starts with a dot (hidden or product-managed folder)"
    if name.lower() == RECORD_FILE:
        return "reserved file name"
    reserved = set()
    for c in ([cli] if cli else CLIS):
        reserved |= {x.lower() for x in PRODUCT_CHILDREN[c]}
    reserved |= {"skills-cursor"}
    if name.lower() in reserved:
        return "'%s' is a product-managed folder" % name
    return None


def case_collisions(paths):
    """Paths that differ only by letter case (break on Windows and macOS)."""
    seen = {}
    clashes = []
    for p in paths:
        k = p.casefold()
        if k in seen and seen[k] != p:
            clashes.append((seen[k], p))
        seen.setdefault(k, p)
    return clashes


def join_safe(root, rel, platform=None):
    """Join a checked relative POSIX path under root using the platform flavour."""
    prob = rel_path_problem(rel)
    if prob:
        raise Refused("Unsafe path '%s': %s." % (rel, prob))
    flavour = pure(platform)
    out = flavour(root)
    for part in rel.split("/"):
        out = out / part
    if is_windows(platform) and len(str(out)) > WINDOWS_MAX_PATH:
        raise Refused("Path too long for Windows (%d characters): %s" % (len(str(out)), rel))
    return out


def is_link_or_junction(path):
    """True for a symlink, or on Windows a junction / other reparse point."""
    try:
        if os.path.islink(path):
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if isjunction and isjunction(path):
            return True
        st = os.lstat(path)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except OSError:
        return False


def real_within(path, root):
    """True if the real (resolved) path is inside the real root."""
    rp = os.path.normcase(os.path.realpath(path))
    rr = os.path.normcase(os.path.realpath(root))
    try:
        return os.path.commonpath([rp, rr]) == rr and rp != rr
    except ValueError:  # different drives on Windows
        return False
