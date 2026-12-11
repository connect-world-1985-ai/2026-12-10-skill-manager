"""Lane A: cached catalog of skill folders in about 60 high-star skill repos.

Decision 21: seeds come from GitHub topic search sorted by stars; decision 20:
refreshed on demand only when the saved catalog is MORE than one week old, with
ETag conditional requests (a 304 does not count against the primary limit).
G11 / design 4.2: extra seeds (STATE_DIR/extra-seeds.txt) are always included.
"""
import time

from .errors import AuthError, CatalogRefreshFailed, GitHubError, NotFound, RateLimited
from . import util

CATALOG_FILE = "catalog.json"
SCHEMA = "skill-manager/catalog/1"
MAX_AGE_SECONDS = 7 * 24 * 3600
SEED_COUNT = 60
TOPIC_QUERIES = [
    ("agent-skills", 1), ("agent-skills", 2), ("claude-skills", 1), ("claude-code-skills", 1),
    ("agent-skill", 1), ("skills-md", 1), ("skill-md", 1),
]
TREE_SPACING = 1.0
MAX_FAILED_FRACTION = 0.10  # more than this share of seeds failing (not 404) rejects the refresh
MIN_CORE_BUDGET = 500
MIN_GRAPHQL_BUDGET = 200


def load(state):
    cat = state.load(CATALOG_FILE)
    if not isinstance(cat, dict) or cat.get("schema") != SCHEMA:
        return None
    return cat


def age_seconds(cat, now):
    if not cat:
        return None
    built = cat.get("built_at_epoch")
    if built is None:
        built = util.parse_iso(cat.get("built_at"))
    return None if built is None else now - float(built)


def needs_refresh(cat, now):
    """True when there is no catalog or it is more than 7 days old (7 days or less: no)."""
    age = age_seconds(cat, now)
    return age is None or age > MAX_AGE_SECONDS


def skill_folders_from_tree(tree_json):
    """Folders that hold a file named exactly SKILL.md (root-level -> '')."""
    out = []
    for t in tree_json.get("tree", []):
        if t.get("type") != "blob":
            continue
        p = t.get("path", "")
        if p.split("/")[-1] != "SKILL.md":
            continue
        out.append(p.rsplit("/", 1)[0] if "/" in p else "")
    return sorted(set(out))


def _extra_seed_meta(client, names):
    """One GraphQL call for the extra seeds' stars, default branch and flags."""
    if not names:
        return {}
    parts, var_defs, variables = [], [], {}
    for i, full in enumerate(names):
        o, n = full.split("/", 1)
        var_defs += ["$o%d:String!" % i, "$n%d:String!" % i]
        variables["o%d" % i], variables["n%d" % i] = o, n
        parts.append("r%d:repository(owner:$o%d,name:$n%d){nameWithOwner databaseId stargazerCount forkCount "
                     "isArchived isFork defaultBranchRef{name}}" % (i, i, i))
    q = "# sm:seed-meta\nquery(%s){rateLimit{cost remaining} %s}" % (",".join(var_defs), " ".join(parts))
    data, _ = client.graphql(q, variables)
    out = {}
    for i, full in enumerate(names):
        v = data.get("r%d" % i)
        if v and v.get("defaultBranchRef"):
            out[full.lower()] = {
                "full_name": v["nameWithOwner"], "id": v.get("databaseId"), "stars": v.get("stargazerCount", 0),
                "forks": v.get("forkCount", 0), "archived": bool(v.get("isArchived")), "fork": bool(v.get("isFork")),
                "default_branch": v["defaultBranchRef"]["name"],
            }
    return out


def refresh(client, state, now=None, reason="on demand", progress=None):
    """Rebuild the catalog. Unchanged repos answer 304 thanks to stored ETags."""
    now = time.time() if now is None else now
    old = load(state) or {}
    old_seeds = {s["full_name"].lower(): s for s in old.get("seeds", [])}
    old_topic = old.get("topic_etags", {})

    budget = client.rate_limit() or {}
    core_rem = (budget.get("core") or {}).get("remaining")
    gql_rem = (budget.get("graphql") or {}).get("remaining")
    if (core_rem is not None and core_rem < MIN_CORE_BUDGET) or (gql_rem is not None and gql_rem < MIN_GRAPHQL_BUDGET):
        raise RateLimited("GitHub budget is low right now (core %s, GraphQL %s left); I kept the old catalog. "
                          "Try again after the hourly reset." % (core_rem, gql_rem))

    repos = {}
    topic_etags, topic_cache = {}, old.get("topic_cache", {})
    new_topic_cache = {}
    for topic, page in TOPIC_QUERIES:
        key = "%s:%d" % (topic, page)
        etag = old_topic.get(key)
        resp = client.repo_search("topic:%s" % topic, page, etag=etag if key in topic_cache else None)
        if resp.status == 304 and key in topic_cache:
            items = topic_cache[key]
            topic_etags[key] = etag
        else:
            items = [{"full_name": i["full_name"], "id": i.get("id"), "stars": i.get("stargazers_count", 0),
                      "forks": i.get("forks_count", 0), "archived": bool(i.get("archived")),
                      "fork": bool(i.get("fork")), "default_branch": i.get("default_branch") or "main"}
                     for i in (resp.json() or {}).get("items", [])]
            if resp.headers.get("etag"):
                topic_etags[key] = resp.headers["etag"]
        new_topic_cache[key] = items
        for it in items:
            k = it["full_name"].lower()
            if it["fork"]:
                continue
            if k not in repos or it["stars"] > repos[k]["stars"]:
                repos[k] = dict(it)
    seeds = sorted(repos.values(), key=lambda r: (-r["stars"], r["full_name"].lower()))[:SEED_COUNT]
    for s in seeds:
        s["extra"] = False

    extra = state.extra_seeds()
    have = {s["full_name"].lower() for s in seeds}
    missing = [e for e in extra if e.lower() not in have]
    meta = _extra_seed_meta(client, missing)
    notes = []
    for e in missing:
        m = meta.get(e.lower())
        if not m:
            notes.append("extra seed %s not found" % e)
            continue
        m["extra"] = True
        seeds.append(m)
    for s in seeds:
        if s["full_name"].lower() in {e.lower() for e in extra}:
            s["extra"] = True

    old_limit = client.limiter.spacing.get("core", 0.0)
    client.limiter.spacing["core"] = TREE_SPACING
    stats = {"seeds": len(seeds), "tree_calls": 0, "not_modified": 0, "errors": 0, "truncated": 0}
    out = []
    hard_failed = []  # seeds whose tree call failed with something other than 404
    try:
        for i, s in enumerate(seeds):
            if progress:
                progress(i + 1, len(seeds), s["full_name"])
            prev = old_seeds.get(s["full_name"].lower())
            headers = None
            if prev and prev.get("etag") and prev.get("default_branch") == s["default_branch"]:
                headers = {"If-None-Match": prev["etag"]}
            try:
                resp = client.rest("repos/%s/git/trees/%s?recursive=1" % (s["full_name"], s["default_branch"]),
                                   headers=headers, ok=(200, 304), expect_json=True)
            except NotFound:
                stats["errors"] += 1
                notes.append("seed %s: tree not found" % s["full_name"])
                continue
            except GitHubError as e:
                if isinstance(e, (RateLimited, AuthError)):
                    raise  # a 401 goes back to Mary (design 11); a rate limit is waited out or reported
                stats["errors"] += 1
                hard_failed.append("%s: %s" % (s["full_name"], e.message[:100]))
                notes.append("seed %s: %s" % (s["full_name"], e.message[:120]))
                if prev:
                    out.append(dict(prev, **{k: s[k] for k in ("stars", "archived", "extra")}))
                continue
            stats["tree_calls"] += 1
            entry = dict(s)
            if resp.status == 304 and prev:
                stats["not_modified"] += 1
                entry.update(etag=prev.get("etag"), tree_sha=prev.get("tree_sha"),
                             truncated=prev.get("truncated", False), folders=prev.get("folders", []))
            else:
                tj = resp.json() or {}
                entry.update(etag=resp.headers.get("etag"), tree_sha=tj.get("sha"),
                             truncated=bool(tj.get("truncated")), folders=skill_folders_from_tree(tj))
                if entry["truncated"]:
                    stats["truncated"] += 1
            out.append(entry)
    finally:
        client.limiter.spacing["core"] = old_limit

    # F1: never save (and never stamp as fresh) a catalog that mostly failed to build.
    kept = "I kept the old catalog." if old.get("seeds") else "No catalog was saved."
    if not seeds:
        raise CatalogRefreshFailed("GitHub returned no skill repositories for the catalog. %s Try again later." % kept)
    if len(hard_failed) > MAX_FAILED_FRACTION * len(seeds):
        raise CatalogRefreshFailed("%d of %d skill repositories could not be read from GitHub (for example %s). %s "
                                   "Try again later." % (len(hard_failed), len(seeds), hard_failed[0],
                                                         kept))

    cat = {
        "schema": SCHEMA,
        "built_at": util.now_iso(lambda: now),
        "built_at_epoch": now,
        "reason": reason,
        "topics": ["%s:%d" % t for t in TOPIC_QUERIES],
        "topic_etags": topic_etags,
        "topic_cache": new_topic_cache,
        "stats": stats,
        "notes": notes,
        "seeds": out,
    }
    state.save(CATALOG_FILE, cat)
    state.log("catalog-refresh", path=state.file(CATALOG_FILE),
              detail={"reason": reason, "seeds": len(out), "folders": sum(len(s.get("folders", [])) for s in out),
                      **stats})
    return cat


def status(cat, now):
    if not cat:
        return {"present": False, "stale": True}
    age = age_seconds(cat, now) or 0
    return {
        "present": True,
        "built_at": cat.get("built_at"),
        "age_days": round(age / 86400.0, 2),
        "stale": needs_refresh(cat, now),
        "seeds": len(cat.get("seeds", [])),
        "extra_seeds": [s["full_name"] for s in cat.get("seeds", []) if s.get("extra")],
        "skill_folders": sum(len(s.get("folders", [])) for s in cat.get("seeds", [])),
        "truncated_trees": sum(1 for s in cat.get("seeds", []) if s.get("truncated")),
        "contains_anthropics_skills": any(s["full_name"].lower() == "anthropics/skills" for s in cat.get("seeds", [])),
    }
