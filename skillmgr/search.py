"""Search pipeline (design sections 2-4, 8-11 as amended by decisions 18-24).

    query -> slug
      Lane A catalog (0 calls) + Lane B code search (3 paced calls)
      -> union / dedupe (repo + folder, lowercase)
      -> gate: tier 1 exact folder name, tier 2 related (whole word), else drop
      -> collapse: one row per repo, "+N more in this repo"
      -> stage 1 GraphQL (50 repos per call): stars, forks, archived, ...
      -> sort: tier, stars desc, forks desc, folder date desc, repo, path
      -> stage 2 GraphQL (one call): SKILL.md name/description, folder tree
         oid, folder date, topics, for the top 20 + 3 spares; fold identical
         copies (same tree oid)
      -> pages of exactly 5 rows; "more" gives the next 5 from memory.
"""
import re

from .errors import NetworkError, RateLimited, UsageError
from . import catalog as catalog_mod
from . import util

PAGE_SIZE = 5
ENRICH_ROWS = 20
ENRICH_SPARES = 3
STAGE1_BATCH = 50
SLUG_MAX = 64
CODE_PER_PAGE = 100
LAST_SEARCH = "last-search.json"


def slugify(query):
    """Lowercase, trim, spaces/underscores -> '-', only [a-z0-9.-], capped length."""
    if query is None:
        raise UsageError("Say what to search for.")
    s = query.strip().lower()
    s = re.sub(r"[\s_]+", "-", s)
    s = re.sub(r"[^a-z0-9.\-]", "", s)
    s = re.sub(r"-{2,}", "-", s).strip("-.")
    if len(s) > SLUG_MAX:
        s = s[:SLUG_MAX].rstrip("-.")
    if not s:
        raise UsageError("The search words have no letters or digits I can search for.")
    return s


def words(text):
    return [w for w in re.split(r"[-_.\s]+", (text or "").lower()) if w]


def last_segment(folder, repo):
    if folder:
        return folder.rstrip("/").split("/")[-1]
    return repo.split("/")[-1]


def tier_for(folder, repo, slug):
    """1 = exact folder name, 2 = related (the slug's words appear as whole
    consecutive words of the folder name), None = dropped."""
    seg = last_segment(folder, repo).lower()
    if seg == slug:
        return 1
    q = words(slug)
    s = words(seg)
    if not q:
        return None
    for i in range(0, len(s) - len(q) + 1):
        if s[i:i + len(q)] == q:
            return 2
    return None


def code_search_plan(slug, deeper=False):
    plan = [("filename:SKILL.md path:skills/%s" % slug, 1),
            ("filename:SKILL.md path:%s" % slug, 1),
            ("filename:SKILL.md path:skills/%s" % slug, 2)]
    if deeper:
        plan += [("filename:SKILL.md path:skills/%s" % slug, 3), ("filename:SKILL.md path:%s" % slug, 2)]
    return plan


def code_items_to_candidates(items):
    out = []
    for it in items or []:
        path = it.get("path", "")
        if it.get("name") != "SKILL.md" or path.split("/")[-1] != "SKILL.md":
            continue  # filename matching is case-insensitive on GitHub; keep exact case only
        repo = (it.get("repository") or {}).get("full_name")
        if not repo:
            continue
        if (it.get("repository") or {}).get("fork"):
            continue
        folder = path.rsplit("/", 1)[0] if "/" in path else ""
        out.append((repo, folder))
    return out


def gather(slug, catalog, client=None, deeper=False, meta=None):
    """Union of both lanes, gated. Returns dict key -> candidate."""
    meta = meta if meta is not None else {}
    pool = {}

    def add(repo, folder, lane, stars=None, archived=None):
        t = tier_for(folder, repo, slug)
        if t is None:
            return
        key = repo.lower() + "::" + folder.lower()
        c = pool.get(key)
        if c is None:
            c = pool[key] = {"repo": repo, "folder": folder, "tier": t, "lanes": [], "stars": stars,
                             "archived": archived}
        if lane not in c["lanes"]:
            c["lanes"].append(lane)
        if stars is not None and c.get("stars") is None:
            c["stars"] = stars

    for seed in (catalog or {}).get("seeds", []):
        for folder in seed.get("folders", []):
            add(seed["full_name"], folder, "catalog", seed.get("stars"), seed.get("archived"))
    meta["code_searches"] = 0
    meta["incomplete"] = False
    if client is not None:
        done_short = set()
        for q, page in code_search_plan(slug, deeper):
            if q in done_short:
                continue
            try:
                resp = client.code_search(q, page, CODE_PER_PAGE)
            except (RateLimited, NetworkError) as e:
                meta["incomplete"] = True
                meta["incomplete_reason"] = e.message
                if not pool:
                    raise
                break
            meta["code_searches"] += 1
            d = resp.json() or {}
            items = d.get("items", [])
            if d.get("incomplete_results"):
                meta["github_incomplete"] = True
            for repo, folder in code_items_to_candidates(items):
                add(repo, folder, "code")
            if len(items) < CODE_PER_PAGE:
                done_short.add(q)  # no further page exists for this query
    return pool


def collapse(pool):
    """One representative row per repo (exact before related, shallower, path)."""
    by_repo = {}
    for c in pool.values():
        by_repo.setdefault(c["repo"].lower(), []).append(c)
    rows = []
    for _, cs in by_repo.items():
        cs.sort(key=lambda c: (c["tier"], c["folder"].count("/") if c["folder"] else -1, c["folder"].lower()))
        rep = dict(cs[0])
        rep["more_in_repo"] = len(cs) - 1
        rep["other_folders"] = [c["folder"] for c in cs[1:]][:50]
        rows.append(rep)
    return rows


def _date_key(value):
    ts = util.parse_iso(value) if value else None
    return -(ts or 0.0)


def sort_key(r):
    return (r["tier"], -(r.get("stars") or 0), -(r.get("forks") or 0), _date_key(r.get("folder_date")),
            r["repo"].lower(), r["folder"].lower())


def sort_rows(rows):
    return sorted(rows, key=sort_key)


def stage1(client, rows, meta):
    """Stars etc. for every gated repo, 50 per GraphQL call, sequential."""
    names = []
    seen = set()
    for r in rows:
        k = r["repo"].lower()
        if k not in seen:
            seen.add(k)
            names.append(r["repo"])
    info = {}
    unresolved = []

    def run(batch):
        var_defs, parts, variables = [], [], {}
        for i, full in enumerate(batch):
            o, n = full.split("/", 1)
            var_defs += ["$o%d:String!" % i, "$n%d:String!" % i]
            variables["o%d" % i], variables["n%d" % i] = o, n
            parts.append("r%d:repository(owner:$o%d,name:$n%d){nameWithOwner databaseId stargazerCount forkCount "
                         "pushedAt isArchived isFork owner{__typename ... on Organization{isVerified}} "
                         "defaultBranchRef{name}}" % (i, i, i))
        q = "# sm:stage1\nquery(%s){rateLimit{cost remaining} %s}" % (",".join(var_defs), " ".join(parts))
        data, _ = client.graphql(q, variables)
        miss = []
        for i, full in enumerate(batch):
            v = data.get("r%d" % i)
            if v:
                info[full.lower()] = v
            else:
                miss.append(full)
        return miss

    for i in range(0, len(names), STAGE1_BATCH):
        unresolved += run(names[i:i + STAGE1_BATCH])
    if unresolved:
        retry = unresolved
        unresolved = []
        for i in range(0, len(retry), STAGE1_BATCH):
            unresolved += run(retry[i:i + STAGE1_BATCH])
    out = []
    for r in rows:
        v = info.get(r["repo"].lower())
        if not v:
            continue
        if v.get("isFork"):
            continue
        owner = v.get("owner") or {}
        r = dict(r)
        r.update(repo=v.get("nameWithOwner") or r["repo"], repo_id=v.get("databaseId"),
                 stars=v.get("stargazerCount") or 0, forks=v.get("forkCount") or 0,
                 pushed_at=v.get("pushedAt"), archived=bool(v.get("isArchived")),
                 owner_type=owner.get("__typename"),
                 verified_org=owner.get("isVerified") if owner.get("__typename") == "Organization" else None,
                 default_branch=(v.get("defaultBranchRef") or {}).get("name"))
        out.append(r)
    meta["unavailable"] = len(unresolved)
    meta["stage1_repos"] = len(names)
    return out


def stage2(client, rows):
    """Enrich rows in place with SKILL.md text, folder oid, folder date, topics."""
    if not rows:
        return rows
    var_defs, parts, variables = [], [], {}
    for i, r in enumerate(rows):
        o, n = r["repo"].split("/", 1)
        f = r["folder"]
        var_defs += ["$o%d:String!" % i, "$n%d:String!" % i, "$e%d:String!" % i, "$m%d:String!" % i]
        variables.update({"o%d" % i: o, "n%d" % i: n, "e%d" % i: "HEAD:%s" % f,
                          "m%d" % i: "HEAD:%s" % ("%s/SKILL.md" % f if f else "SKILL.md")})
        hist = "history(first:1){nodes{oid committedDate}}"
        if f:
            var_defs.append("$p%d:String!" % i)
            variables["p%d" % i] = f
            hist = "history(path:$p%d,first:1){nodes{oid committedDate}}" % i
        parts.append("c%d:repository(owner:$o%d,name:$n%d){nameWithOwner repositoryTopics(first:6){nodes{topic{name}}} "
                     "defaultBranchRef{name target{oid ... on Commit{tree{oid} %s}}} "
                     "folder:object(expression:$e%d){__typename oid} md:object(expression:$m%d){... on Blob{text byteSize}}}"
                     % (i, i, i, hist, i, i))
    q = "# sm:stage2\nquery(%s){rateLimit{cost remaining} %s}" % (",".join(var_defs), " ".join(parts))
    data, _ = client.graphql(q, variables)
    for i, r in enumerate(rows):
        v = data.get("c%d" % i)
        r["enriched"] = True
        if not v:
            r["gone"] = True
            continue
        target = ((v.get("defaultBranchRef") or {}).get("target") or {})
        nodes = ((target.get("history") or {}).get("nodes") or [{}])
        folder_obj = v.get("folder") or {}
        oid = folder_obj.get("oid")
        if not r["folder"]:
            oid = (target.get("tree") or {}).get("oid") or oid
        md = v.get("md") or {}
        if md.get("text") is None or not oid:
            r["gone"] = True
            continue
        fm, ok = util.parse_frontmatter(md.get("text"))
        r.update(folder_tree_oid=oid, folder_date=nodes[0].get("committedDate") if nodes else None,
                 folder_commit=nodes[0].get("oid") if nodes else None,
                 head_at_search=target.get("oid"),
                 topics=[x["topic"]["name"] for x in ((v.get("repositoryTopics") or {}).get("nodes") or [])],
                 name=fm.get("name") if isinstance(fm.get("name"), str) else None,
                 description=(fm.get("description") or "")[:300] if isinstance(fm.get("description"), str) else None,
                 frontmatter_ok=ok)
    return rows


def fold_copies(rows):
    """Identical tree oid = byte-identical folder: keep the highest-star row."""
    groups = {}
    order = []
    for r in rows:
        k = r.get("folder_tree_oid") or ("%s::%s" % (r["repo"].lower(), r["folder"].lower()))
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(r)
    out = []
    for k in order:
        cs = sorted(groups[k], key=lambda c: (-(c.get("stars") or 0), c["repo"].lower()))
        rep = dict(cs[0])
        rep["copies"] = len(cs)
        rep["copy_of"] = ["%s::%s" % (c["repo"], c["folder"]) for c in cs[1:]]
        out.append(rep)
    return out


def enrich_block(client, rows, start, count):
    """Make rows[start:start+count] enriched (stage 2), dropping gone rows and
    folding copies; later unenriched rows move up to fill the block."""
    while True:
        block = [r for r in rows[start:] if not r.get("enriched")][:count + ENRICH_SPARES]
        done_part = rows[:start]
        tail = rows[start:]
        need = [r for r in tail[:count] if not r.get("enriched")]
        if not need or not block:
            break
        stage2(client, block)
        kept = [r for r in tail if not r.get("gone")]
        enriched = [r for r in kept if r.get("enriched")]
        rest = [r for r in kept if not r.get("enriched")]
        enriched = sort_rows(fold_copies(enriched))
        rows[:] = done_part + enriched + rest
    return rows


def run_search(query, client, catalog, deeper=False):
    slug = slugify(query)
    meta = {"query": query, "slug": slug, "catalog_seeds": len((catalog or {}).get("seeds", []))}
    pool = gather(slug, catalog, client, deeper, meta)
    rows = collapse(pool)
    meta["gated"] = len(pool)
    meta["exact_repos"] = sum(1 for r in rows if r["tier"] == 1)
    meta["related_repos"] = sum(1 for r in rows if r["tier"] == 2)
    rows = stage1(client, rows, meta) if rows else rows
    rows = sort_rows(rows)
    rows = enrich_block(client, rows, 0, ENRICH_ROWS)
    meta["total_rows"] = len(rows)
    return rows, meta


def page(rows, shown_upto, size=PAGE_SIZE):
    start = shown_upto
    return rows[start:start + size], start


def save_last(state, query, slug, rows, meta, shown_upto, now_iso):
    state.save(LAST_SEARCH, {
        "schema": "skill-manager/last-search/1",
        "query": query, "slug": slug, "searched_at": now_iso, "shown_upto": shown_upto,
        "meta": meta, "rows": rows,
    })


def load_last(state):
    d = state.load(LAST_SEARCH)
    if not isinstance(d, dict) or d.get("schema") != "skill-manager/last-search/1":
        return None
    return d


def catalog_for_search(client, state, now, notify=None):
    """Age gate (decision 20): refresh first when missing or older than a week."""
    cat = catalog_mod.load(state)
    info = {"refreshed": False, "stale_used": False}
    if catalog_mod.needs_refresh(cat, now):
        if notify:
            notify("Refreshing the skill catalog first; this takes about a minute.")
        try:
            cat = catalog_mod.refresh(client, state, now, reason="older than a week" if cat else "missing")
            info["refreshed"] = True
        except (RateLimited, NetworkError) as e:
            if not cat:
                raise
            info["stale_used"] = True
            info["stale_reason"] = e.message
    return cat, info
