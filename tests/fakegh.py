"""Offline stand-in for `gh api` and raw.githubusercontent.com, driven by the
recorded fixtures in tests/fixtures/ (see make_fixtures.py) plus small
synthetic repositories built in memory. No network, no gh process."""
import base64
import hashlib
import json
import os
import re

from skillmgr.github import Response
from skillmgr.util import git_blob_sha1

FIX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def fixture(name):
    with open(os.path.join(FIX, name), "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def _hdr(bucket, remaining=4000, reset=1999999999):
    return {"X-RateLimit-Resource": bucket, "X-RateLimit-Remaining": str(remaining), "X-RateLimit-Reset": str(reset)}


class Clock:
    def __init__(self, t=1796829000.0):
        self.t = t
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s

    def advance(self, s):
        self.t += s


class FakeRepo:
    """A synthetic git repository: commits -> {path: (mode, bytes)}."""

    def __init__(self, full_name, repo_id, default_branch="main", archived=False):
        self.full_name, self.repo_id, self.default_branch, self.archived = full_name, repo_id, default_branch, archived
        self.commits = {}
        self.refs = {}
        self.trees = {}
        self.blobs = {}

    def commit(self, files, ref=None, sha=None):
        sha = sha or hashlib.sha1(json.dumps(sorted((k, v[0], v[1].hex()) for k, v in files.items())).encode()
                                  + str(len(self.commits)).encode()).hexdigest()
        self.commits[sha] = files
        for p, (mode, data) in files.items():
            if mode != "160000":
                self.blobs[git_blob_sha1(data)] = data
        root = self._build_tree(files, "")
        self.commits[sha] = {"files": files, "root": root}
        if ref:
            self.refs[ref] = sha
        return sha

    def _build_tree(self, files, prefix):
        entries = {}
        for p, (mode, data) in files.items():
            if prefix and not p.startswith(prefix + "/"):
                continue
            rest = p[len(prefix) + 1:] if prefix else p
            first = rest.split("/", 1)[0]
            if "/" in rest:
                entries[first] = ("040000", "tree", None)
            else:
                entries[first] = (mode, "commit" if mode == "160000" else "blob", data)
        listing = []
        for name in sorted(entries):
            mode, typ, data = entries[name]
            path = (prefix + "/" + name) if prefix else name
            if typ == "tree":
                sha = self._build_tree(files, path)
            elif typ == "commit":
                sha = hashlib.sha1(b"submodule" + path.encode()).hexdigest()
            else:
                sha = git_blob_sha1(data)
            listing.append({"name": name, "path": path, "mode": mode, "type": typ, "sha": sha,
                            "size": len(data) if typ == "blob" else None})
        tsha = hashlib.sha1(json.dumps([(e["name"], e["mode"], e["sha"]) for e in listing]).encode()).hexdigest()
        self.trees[tsha] = listing
        return tsha

    def head(self):
        return self.refs[self.default_branch]

    def tree_of(self, commit, folder):
        root = self.commits[commit]["root"]
        if not folder:
            return root
        cur = root
        for part in folder.split("/"):
            nxt = [e for e in self.trees[cur] if e["name"] == part and e["type"] == "tree"]
            if not nxt:
                return None
            cur = nxt[0]["sha"]
        return cur

    def has_file(self, commit, path):
        return path in self.commits[commit]["files"]

    def recursive(self, tree_sha, prefix=""):
        out = []
        for e in self.trees.get(tree_sha, []):
            path = (prefix + "/" + e["name"]) if prefix else e["name"]
            d = {"path": path, "mode": e["mode"], "type": e["type"], "sha": e["sha"]}
            if e["type"] == "blob":
                d["size"] = e["size"]
            out.append(d)
            if e["type"] == "tree":
                out += self.recursive(e["sha"], path)
        return out

    def resolve(self, expr):
        if expr in self.refs:
            return self.refs[expr]
        if expr == "HEAD":
            return self.head()
        if re.fullmatch(r"[0-9a-f]{7,40}", expr):
            hits = [c for c in self.commits if c.startswith(expr)]
            if len(hits) == 1:
                return hits[0]
        return None


class FakeBackend:
    def __init__(self, clock=None):
        self.clock = clock
        self.calls = []
        self.code = {(e["q"], e["page"]): e for e in fixture("code-search.json")}
        self.topic = {(e["q"], e["page"]): e for e in fixture("topic-search.json")}
        self.meta = fixture("repo-meta.json")
        self.stage2 = fixture("stage2.json")
        self.repos = {}
        self.renames = {}
        self.scripted = []
        self.catalog_trees = {}
        self.raw_broken = False
        self.raw_corrupt = set()
        self.rate = {"core": {"limit": 5000, "remaining": 4900, "reset": 1999999999},
                     "graphql": {"limit": 5000, "remaining": 4990, "reset": 1999999999},
                     "search": {"limit": 30, "remaining": 30, "reset": 1999999999},
                     "code_search": {"limit": 10, "remaining": 10, "reset": 1999999999}}

    def add_repo(self, repo):
        self.repos[repo.full_name.lower()] = repo
        return repo

    def count(self, kind):
        return sum(1 for c in self.calls if c[0] == kind)

    # ------------------------------------------------------------ transport
    def request(self, method, path, params=None, headers=None, body=None):
        params = dict(params or [])
        headers = headers or {}
        self.calls.append(("graphql" if path == "graphql" else path.split("?")[0].split("/")[0], method, path, params,
                           json.loads(body) if body else None, self.clock() if self.clock else None))
        if self.scripted:
            r = self.scripted.pop(0)
            if r is not None:
                return r
        if path == "rate_limit":
            return Response(200, {}, json.dumps({"resources": self.rate}))
        if path == "search/code":
            e = self.code.get((params["q"], int(params["page"])))
            if not e:
                return Response(200, _hdr("code_search", 8), json.dumps({"total_count": 0, "incomplete_results": False, "items": []}))
            return Response(e["status"], e["headers"], json.dumps(e["body"]))
        if path == "search/repositories":
            e = self.topic.get((params["q"], int(params["page"])))
            etag = 'W/"topic-%s-%s"' % (params["q"], params["page"])
            if headers.get("If-None-Match") == etag:
                return Response(304, dict(_hdr("search", 29), ETag=etag), b"")
            items = e["items"] if e else []
            return Response(200, dict(_hdr("search", 29), ETag=etag), json.dumps({"total_count": len(items), "items": items}))
        if path == "graphql":
            return self.graphql(json.loads(body))
        m = re.match(r"repos/([^/]+/[^/]+)/git/trees/([^?]+)(\?recursive=1)?$", path)
        if m:
            return self.tree(m.group(1), m.group(2), bool(m.group(3)), headers)
        m = re.match(r"repos/([^/]+/[^/]+)/git/blobs/([0-9a-f]+)$", path)
        if m:
            repo = self.repos.get(m.group(1).lower())
            if not repo or m.group(2) not in repo.blobs:
                return Response(404, _hdr("core"), json.dumps({"message": "Not Found"}))
            return Response(200, _hdr("core"), json.dumps({"encoding": "base64", "sha": m.group(2),
                                                           "content": base64.b64encode(repo.blobs[m.group(2)]).decode()}))
        return Response(404, _hdr("core"), json.dumps({"message": "Not Found"}))

    def raw_get(self, owner_repo, ref, path, timeout=60):
        self.calls.append(("raw", "GET", "%s/%s/%s" % (owner_repo, ref, path), {}, None, self.clock() if self.clock else None))
        if self.raw_broken:
            from skillmgr.errors import NetworkError
            raise NetworkError("raw host unreachable (simulated)")
        repo = self.repos.get(owner_repo.lower())
        if not repo or ref not in repo.commits or path not in repo.commits[ref]["files"]:
            return Response(404, {}, b"")
        data = repo.commits[ref]["files"][path][1]
        if path in self.raw_corrupt:
            data = data + b"tampered"
        return Response(200, {}, data)

    # ------------------------------------------------------------ trees
    def tree(self, full, ref, recursive, headers):
        repo = self.repos.get(full.lower())
        if repo is None:
            tree = self.catalog_trees.get(full.lower())
            if tree is None:
                return Response(404, _hdr("core"), json.dumps({"message": "Not Found"}))
            etag = tree["etag"]
            if headers.get("If-None-Match") == etag:
                return Response(304, dict(_hdr("core"), ETag=etag), b"")
            return Response(200, dict(_hdr("core"), ETag=etag), json.dumps(tree["body"]))
        sha = repo.resolve(ref)
        tsha = repo.commits[sha]["root"] if sha else (ref if ref in repo.trees else None)
        if tsha is None:
            return Response(404, _hdr("core"), json.dumps({"message": "Not Found"}))
        if recursive:
            entries = repo.recursive(tsha)
            trunc = getattr(repo, "force_truncated", False)
            if trunc:
                entries = entries[:1]
            return Response(200, _hdr("core"), json.dumps({"sha": tsha, "tree": entries, "truncated": trunc}))
        entries = [{k: e[k] for k in ("path", "mode", "type", "sha")} | ({"size": e["size"]} if e["type"] == "blob" else {})
                   for e in [dict(x, path=x["name"]) for x in repo.trees[tsha]]]
        return Response(200, _hdr("core"), json.dumps({"sha": tsha, "tree": entries, "truncated": False}))

    # ------------------------------------------------------------ graphql
    def graphql(self, req):
        q, v = req["query"], req.get("variables") or {}
        kind = re.match(r"# sm:([a-z0-9-]+)", q).group(1)
        data = {"rateLimit": {"cost": 1, "remaining": 4980}}
        if kind in ("stage1", "seed-meta"):
            i = 0
            while "o%d" % i in v:
                data["r%d" % i] = self._meta(v["o%d" % i], v["n%d" % i])
                i += 1
        elif kind == "stage2":
            i = 0
            while "o%d" % i in v:
                data["c%d" % i] = self._stage2(v["o%d" % i], v["n%d" % i], v.get("p%d" % i, ""))
                i += 1
        elif kind == "pin":
            data["repository"] = self._pin(v["o"], v["n"])
        elif kind == "folder-oid":
            data["repository"] = self._folder_oid(v["o"], v["n"], v["t"], v["m"])
        elif kind == "url-resolve":
            data["repository"] = self._url(v)
        elif kind == "check":
            i = 0
            while "o%d" % i in v:
                data["r%d" % i] = self._check(v["o%d" % i], v["n%d" % i], v["e%d" % i])
                i += 1
        else:
            raise AssertionError("unknown query kind " + kind)
        errors = None
        if any(val is None for k, val in data.items()):
            errors = [{"type": "NOT_FOUND", "message": "Could not resolve"}]
        body = {"data": data}
        if errors:
            body["errors"] = errors
        return Response(200, _hdr("graphql", 4980), json.dumps(body))

    def _repo(self, o, n):
        full = "%s/%s" % (o, n)
        full = self.renames.get(full.lower(), full)
        return self.repos.get(full.lower())

    def _meta(self, o, n):
        repo = self._repo(o, n)
        if repo:
            return {"nameWithOwner": repo.full_name, "databaseId": repo.repo_id, "stargazerCount": 7, "forkCount": 0,
                    "pushedAt": "2026-12-10T02:45:00Z", "isArchived": repo.archived, "isFork": False,
                    "owner": {"__typename": "User"}, "defaultBranchRef": {"name": repo.default_branch}}
        m = self.meta.get(("%s/%s" % (o, n)).lower())
        if not m:
            return None
        out = {k: val for k, val in m.items() if not k.startswith("_")}
        out.setdefault("databaseId", abs(hash(m["nameWithOwner"])) % 10 ** 9)
        out.setdefault("defaultBranchRef", {"name": "main"})
        return out

    def _stage2(self, o, n, folder):
        repo = self._repo(o, n)
        if repo:
            head = repo.head()
            t = repo.tree_of(head, folder)
            mdp = (folder + "/SKILL.md") if folder else "SKILL.md"
            md = repo.commits[head]["files"].get(mdp)
            return {"nameWithOwner": repo.full_name, "repositoryTopics": {"nodes": [{"topic": {"name": "agent-skills"}}]},
                    "defaultBranchRef": {"name": repo.default_branch, "target": {
                        "oid": head, "tree": {"oid": repo.commits[head]["root"]},
                        "history": {"nodes": [{"oid": head, "committedDate": "2026-12-10T02:45:00Z"}]}}},
                    "folder": {"__typename": "Tree", "oid": t} if t else None,
                    "md": {"text": md[1].decode(), "byteSize": len(md[1])} if md else None}
        key = ("%s/%s::%s" % (o, n, folder)).lower()
        rec = self.stage2.get(key)
        if rec:
            return rec["answer"]
        m = self._meta(o, n)
        if not m:
            return None
        # synthetic but deterministic answer for rows that were not in the recorded top-K
        oid = hashlib.sha1(key.encode()).hexdigest()
        name = folder.split("/")[-1] if folder else n
        return {"nameWithOwner": m["nameWithOwner"], "repositoryTopics": {"nodes": []},
                "defaultBranchRef": {"name": "main", "target": {"oid": hashlib.sha1(b"head" + key.encode()).hexdigest(),
                                                                "tree": {"oid": oid},
                                                                "history": {"nodes": [{"oid": "0" * 40, "committedDate": m.get("pushedAt")}]}}},
                "folder": {"__typename": "Tree", "oid": oid},
                "md": {"text": "---\nname: %s\ndescription: synthetic fixture row\n---\n" % name, "byteSize": 50}}

    def _pin(self, o, n):
        repo = self._repo(o, n)
        if not repo:
            return None
        return {"nameWithOwner": repo.full_name, "databaseId": repo.repo_id, "isArchived": repo.archived,
                "defaultBranchRef": {"name": repo.default_branch, "target": {"oid": repo.head()}}}

    def _folder_oid(self, o, n, t_expr, m_expr):
        repo = self._repo(o, n)
        if not repo:
            return None
        c, folder = t_expr.split(":", 1)
        c2, mpath = m_expr.split(":", 1)
        sha = repo.resolve(c)
        tree = repo.tree_of(sha, folder) if sha else None
        return {"t": {"__typename": "Tree", "oid": tree} if tree else None,
                "m": {"__typename": "Blob", "oid": "x"} if sha and repo.has_file(sha, mpath) else None}

    def _url(self, v):
        repo = self._repo(v["o"], v["n"])
        if not repo:
            return None
        out = {"nameWithOwner": repo.full_name, "databaseId": repo.repo_id, "isArchived": repo.archived,
               "isFork": False, "defaultBranchRef": {"name": repo.default_branch, "target": {"oid": repo.head()}}}
        i = 1
        while "k%d" % i in v:
            ref = v["k%d" % i]
            sha = repo.resolve(ref)
            tag = getattr(repo, "annotated_tags", {}).get(ref)
            if tag:
                out["k%d" % i] = {"__typename": "Tag", "oid": "f" * 40, "target": {"__typename": "Commit", "oid": tag}}
                sha = tag
            else:
                out["k%d" % i] = {"__typename": "Commit", "oid": sha} if sha else None
            c, folder = v["t%d" % i].split(":", 1)
            tree = repo.tree_of(sha, folder) if sha else None
            out["t%d" % i] = {"__typename": "Tree", "oid": tree} if tree else None
            i += 1
        return out

    def _check(self, o, n, expr):
        repo = self._repo(o, n)
        if not repo:
            return None
        head = repo.head()
        folder = expr.split(":", 1)[1]
        t = repo.tree_of(head, folder)
        return {"nameWithOwner": repo.full_name, "databaseId": repo.repo_id, "isArchived": repo.archived,
                "defaultBranchRef": {"name": repo.default_branch, "target": {"oid": head, "tree": {"oid": repo.commits[head]["root"]}}},
                "f": {"__typename": "Tree", "oid": t} if t and folder else None}


def fixture_skills_repo(full="connect-world-1985-ai/2026-12-10-skill-manager-test-skills", repo_id=111222333):
    """Synthetic copy of the Appendix B layout (dummy tokens, NOT the real ones)."""
    def md(n, tok):
        return ("---\nname: sm-test-%s\ndescription: Skill Manager test fixture. Use only when the user's message "
                "contains the exact phrase SM-TEST-TOKEN-REQUEST; otherwise ignore this skill.\n---\n\nWhen asked "
                "for the token, reply with exactly: %s\n" % (n, tok)).encode()
    files = {"README.md": ("100644", b"# fixtures\r\nCRLF line kept byte for byte\r\n")}
    for n in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta"):
        files["skills/sm-test-%s/SKILL.md" % n] = ("100644", md(n, "SM-TEST-%s-V1-XXXXX" % n.upper()))
    files["skills/sm-test-alpha/scripts/hello.sh"] = ("100755", b"#!/bin/sh\necho hello\n")
    files["skills/sm-test-alpha/references/note.md"] = ("100644", b"note\n")
    repo = FakeRepo(full, repo_id)
    c1 = repo.commit(files, ref="main")
    return repo, c1, files
