"""GitHub URL parser and resolver (design section 6).

Accepted: https://github.com/o/r[/|.git], .../tree/<ref>/<path>, .../blob/<ref>/<path>,
raw.githubusercontent.com/o/r/<ref>/<path> (also refs/heads/..., refs/tags/...),
with branch names that contain '/', tags, full and short SHAs. Query strings and
fragments are ignored; www.github.com is accepted. Everything else is refused:
other hosts, gists, pull requests, issues, releases, and so on.

Pin (decision 23, design 6.3): a repo-root URL pins the default-branch HEAD at
that moment; a URL that names a branch, tag or commit pins the commit that ref
resolves to.
"""
import re
import urllib.parse

from .errors import NeedsChoice, NotFound, UsageError

GITHUB_HOSTS = {"github.com", "www.github.com"}
RAW_HOST = "raw.githubusercontent.com"
OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
NOT_REPO_OWNERS = {"orgs", "settings", "marketplace", "topics", "search", "apps", "sponsors", "features",
                   "login", "notifications", "explore", "collections", "trending", "users", "enterprise",
                   "codespaces", "issues", "pulls"}
MAX_SPLITS = 12


class ParsedURL:
    def __init__(self, owner, repo, kind, rest, url):
        self.owner, self.repo, self.kind, self.rest, self.url = owner, repo, kind, rest, url

    @property
    def full_name(self):
        return "%s/%s" % (self.owner, self.repo)

    def splits(self):
        """Every (ref, path) split of the segments after tree/blob/raw."""
        out = []
        for k in range(1, min(len(self.rest), MAX_SPLITS) + 1):
            out.append(("/".join(self.rest[:k]), "/".join(self.rest[k:])))
        return out

    def as_dict(self):
        return {"owner": self.owner, "repo": self.repo, "kind": self.kind, "rest": self.rest}


def parse_github_url(url):
    if not url or not url.strip():
        raise UsageError("Paste a GitHub address.")
    s = url.strip()
    if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", s):
        s = "https://" + s
    u = urllib.parse.urlsplit(s)
    if u.scheme.lower() not in ("http", "https"):
        raise UsageError("Only https GitHub addresses are supported.")
    host = (u.hostname or "").lower()
    if u.username or u.password or u.port:
        raise UsageError("That address has a user name or port in it; paste a plain GitHub address.")
    segs = [urllib.parse.unquote(x) for x in u.path.split("/") if x]
    if host == RAW_HOST:
        if len(segs) < 4:
            raise UsageError("That raw.githubusercontent.com address does not name a file.")
        owner, repo, rest = segs[0], segs[1], segs[2:]
        if rest[:2] in (["refs", "heads"], ["refs", "tags"]):
            rest = rest[2:]
        kind = "raw"
    elif host in GITHUB_HOSTS:
        if len(segs) < 2:
            raise UsageError("That GitHub address does not name a repository.")
        owner, repo, rest = segs[0], segs[1], segs[2:]
        if repo.endswith(".git"):
            repo = repo[:-4]
        if not rest:
            kind = "root"
        elif rest[0] in ("tree", "blob") and len(rest) >= 2:
            kind, rest = rest[0], rest[1:]
        else:
            raise UsageError("Unsupported GitHub URL form (/%s). Paste the repository address or a "
                             "folder address (…/tree/<branch>/<folder>)." % "/".join(rest[:2]))
    else:
        raise UsageError("Only GitHub addresses are supported (github.com or raw.githubusercontent.com).")
    if owner.lower() in NOT_REPO_OWNERS or not OWNER_RE.match(owner):
        raise UsageError("'%s' is not a GitHub repository owner." % owner)
    if repo in (".", "..") or not REPO_RE.match(repo):
        raise UsageError("'%s' is not a valid repository name." % repo)
    for seg in rest:
        if seg in (".", ".."):
            raise UsageError("The address contains '..'.")
    if kind in ("blob", "raw") and len(rest) < 2:
        raise UsageError("That file address has no file path.")
    return ParsedURL(owner, repo, kind, rest, url.strip())


def folder_for(kind, path):
    """tree -> the path itself; blob/raw -> the folder of the file."""
    if kind in ("blob", "raw"):
        return path.rsplit("/", 1)[0] if "/" in path else ""
    return path.strip("/")


def resolve(client, parsed):
    """One GraphQL call: canonical repo (follows renames), default branch HEAD,
    and every ref/path split. Returns a dict with repo info, pin and folder."""
    var_defs = ["$o:String!", "$n:String!"]
    variables = {"o": parsed.owner, "n": parsed.repo}
    parts = []
    splits = parsed.splits() if parsed.kind != "root" else []
    for i, (ref, path) in enumerate(splits, 1):
        folder = folder_for(parsed.kind, path)
        var_defs += ["$k%d:String!" % i, "$t%d:String!" % i]
        variables["k%d" % i] = ref
        variables["t%d" % i] = "%s:%s" % (ref, folder)
        parts.append("k%d:object(expression:$k%d){__typename oid ... on Tag{target{__typename oid}}} "
                     "t%d:object(expression:$t%d){__typename oid}" % (i, i, i, i))
    q = ("# sm:url-resolve\nquery(%s){rateLimit{cost remaining} repository(owner:$o,name:$n){nameWithOwner "
         "databaseId isArchived isFork defaultBranchRef{name target{oid}} %s}}" % (",".join(var_defs), " ".join(parts)))
    data, _ = client.graphql(q, variables)
    repo = data.get("repository")
    if not repo:
        raise NotFound("Repository %s was not found, or it is private." % parsed.full_name)
    full = repo["nameWithOwner"]
    out = {"repo": full, "repo_id": repo.get("databaseId"), "archived": bool(repo.get("isArchived")),
           "default_branch": (repo.get("defaultBranchRef") or {}).get("name"), "notes": [],
           "source_url": parsed.url}
    if full.lower() != parsed.full_name.lower():
        out["notes"].append("renamed to %s" % full)
    if parsed.kind == "root":
        head = ((repo.get("defaultBranchRef") or {}).get("target") or {}).get("oid")
        if not head:
            raise NotFound("Repository %s has no default branch." % full)
        out.update(pin=head, folder="", ref=out["default_branch"], ref_kind="default branch HEAD")
        return out
    found = []
    for i, (ref, path) in enumerate(splits, 1):
        k = repo.get("k%d" % i)
        if not k:
            continue
        commit = None
        if k.get("__typename") == "Commit":
            commit = k.get("oid")
        elif k.get("__typename") == "Tag" and (k.get("target") or {}).get("__typename") == "Commit":
            commit = k["target"]["oid"]
        if not commit:
            continue
        t = repo.get("t%d" % i)
        folder_ok = (folder_for(parsed.kind, path) == "") or bool(t and t.get("__typename") == "Tree")
        found.append({"ref": ref, "path": path, "commit": commit, "folder_ok": folder_ok})
    if not found:
        raise NotFound("The branch, tag or commit in that address was not found in %s." % full)
    good = [f for f in found if f["folder_ok"]]
    if not good:
        raise NotFound("That folder does not exist in %s at %s." % (full, found[-1]["ref"]))
    if len(good) > 1 and len({g["commit"] for g in good}) > 1:
        raise NeedsChoice("That address could mean more than one branch: %s. Paste an address with the "
                          "commit SHA instead." % ", ".join(g["ref"] for g in good),
                          {"choices": [g["ref"] for g in good]})
    g = good[-1]
    ref = g["ref"]
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        kind = "commit"
    elif re.fullmatch(r"[0-9a-f]{7,39}", ref):
        kind = "short commit"
    else:
        kind = "branch or tag"
    out.update(pin=g["commit"], folder=folder_for(parsed.kind, g["path"]), ref=ref, ref_kind=kind)
    if parsed.kind in ("blob", "raw") and not g["path"].endswith("SKILL.md"):
        out["notes"].append("file address that is not SKILL.md: using its folder")
    return out


def pin_default_head(client, full_name):
    """Decision 23: the default-branch HEAD commit at the moment of selection."""
    o, n = full_name.split("/", 1)
    q = ("# sm:pin\nquery($o:String!,$n:String!){rateLimit{cost remaining} repository(owner:$o,name:$n){"
         "nameWithOwner databaseId isArchived defaultBranchRef{name target{oid}}}}")
    data, _ = client.graphql(q, {"o": o, "n": n})
    repo = data.get("repository")
    if not repo or not repo.get("defaultBranchRef"):
        raise NotFound("Repository %s was not found, or it is private." % full_name)
    return {"repo": repo["nameWithOwner"], "repo_id": repo.get("databaseId"), "archived": bool(repo.get("isArchived")),
            "default_branch": repo["defaultBranchRef"]["name"], "pin": repo["defaultBranchRef"]["target"]["oid"]}


def folder_tree_oid(client, full_name, commit, folder):
    """Tree oid of a (non-root) folder at an exact commit, plus whether SKILL.md is there.
    The repo root is handled by the trees API on the commit itself (see install)."""
    if not folder:
        raise ValueError("folder_tree_oid() is for non-root folders")
    o, n = full_name.split("/", 1)
    md = "%s:%s" % (commit, ("%s/SKILL.md" % folder) if folder else "SKILL.md")
    q = ("# sm:folder-oid\nquery($o:String!,$n:String!,$t:String!,$m:String!){rateLimit{cost remaining} "
         "repository(owner:$o,name:$n){t:object(expression:$t){__typename oid} m:object(expression:$m){__typename oid}}}")
    data, _ = client.graphql(q, {"o": o, "n": n, "t": "%s:%s" % (commit, folder), "m": md})
    repo = data.get("repository") or {}
    t = repo.get("t")
    if not t or t.get("__typename") != "Tree":
        raise NotFound("Folder '%s' does not exist in %s at commit %s." % (folder or "(repo root)", full_name, commit[:7]))
    return t["oid"], bool(repo.get("m"))
