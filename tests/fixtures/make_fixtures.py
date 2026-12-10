#!/usr/bin/env python3
"""Regenerate the trimmed test fixtures from the recorded design evidence.

Source (read-only, never modified):
  /workspace/2026-12-09-skill-search-research/2026-12-09-raw/
Recorded on 2026-12-09 23:00-23:20 Asia/Kuala_Lumpur by the search-layer design work.
Only fields the tests need are kept (public GitHub metadata; no credentials).
This script is NOT run by the tests; it documents how the fixture files were made.
"""
import glob
import json
import os
import re
import sys

RAW = sys.argv[1] if len(sys.argv) > 1 else "/workspace/2026-12-09-skill-search-research/2026-12-09-raw/"
OUT = os.path.dirname(os.path.abspath(__file__))


def load(name):
    with open(os.path.join(RAW, name), "rb") as f:
        return json.loads(f.read().decode("utf-8"))


def headers_of(raw_name):
    hdr = {}
    with open(os.path.join(RAW, raw_name), "rb") as f:
        text = f.read().decode("utf-8", "replace")
    head = text.split("\n\n", 1)[0] if "\n\n" in text else text.split("\r\n\r\n", 1)[0]
    lines = head.splitlines()
    status = int(lines[0].split()[1])
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            if k.lower().startswith("x-ratelimit") or k.lower() in ("etag", "retry-after"):
                hdr[k.strip()] = v.strip()
    return status, hdr


def cmd_of(meta_name):
    with open(os.path.join(RAW, meta_name), "r", encoding="utf-8") as f:
        first = f.readline()
    q = re.search(r"-f q='([^']*)'", first).group(1)
    page = int(re.search(r"-f page=(\d+)", first).group(1))
    return q, page


def trim_code(body):
    return {"total_count": body.get("total_count"), "incomplete_results": body.get("incomplete_results"),
            "items": [{"name": i["name"], "path": i["path"], "sha": i.get("sha"),
                       "repository": {"full_name": i["repository"]["full_name"], "id": i["repository"].get("id"),
                                      "fork": i["repository"].get("fork", False)}} for i in body.get("items", [])]}


def main():
    cs = []
    for base in ["design-e2e-pdf-a", "design-e2e-pdf-b", "design-e2e-pdf-c", "design-e2e-research-a",
                 "design-e2e-research-b", "design-e2e-research-c", "design-q8-empty", "design-q9-multi-slug"]:
        q, page = cmd_of(base + ".meta.txt")
        status, hdr = headers_of(base + ".raw.txt")
        cs.append({"source": base, "q": q, "page": page, "status": status, "headers": hdr,
                   "body": trim_code(load(base + ".json"))})
    json.dump(cs, open(os.path.join(OUT, "code-search.json"), "w"), indent=0)

    topics = []
    for f in sorted(glob.glob(os.path.join(RAW, "design-q6-topic-*.json"))):
        base = os.path.basename(f)[:-5]
        with open(os.path.join(RAW, base + ".meta.txt"), encoding="utf-8") as fh:
            first = fh.readline()
        q = re.search(r"-f q='([^']*)'", first).group(1)
        page = int(re.search(r"-f page=(\d+)", first).group(1))
        body = load(base + ".json")
        topics.append({"source": base, "q": q, "page": page, "items": [
            {k: i.get(k) for k in ("id", "full_name", "stargazers_count", "forks_count", "archived", "fork",
                                   "default_branch", "pushed_at")} | {"owner_type": i["owner"]["type"]}
            for i in body["items"]]})
    json.dump(topics, open(os.path.join(OUT, "topic-search.json"), "w"), indent=0)

    meta = {}
    for t in topics:
        for i in t["items"]:
            meta[i["full_name"].lower()] = {
                "nameWithOwner": i["full_name"], "databaseId": i["id"], "stargazerCount": i["stargazers_count"],
                "forkCount": i["forks_count"], "pushedAt": i["pushed_at"], "isArchived": i["archived"],
                "isFork": i["fork"], "owner": {"__typename": i["owner_type"]},
                "defaultBranchRef": {"name": i["default_branch"]}, "_source": t["source"]}
    for f in sorted(glob.glob(os.path.join(RAW, "design-gql-*.json")) +
                    glob.glob(os.path.join(RAW, "design-merge*-graphql.json"))):
        d = json.load(open(f))["data"]
        for k, v in d.items():
            if k == "rateLimit" or not v:
                continue
            m = meta.setdefault(v["nameWithOwner"].lower(), {})
            for fld in ("nameWithOwner", "stargazerCount", "forkCount", "pushedAt", "isArchived", "isFork", "owner"):
                if fld in v:
                    m[fld] = v[fld]
            if "defaultBranchRef" in v and v["defaultBranchRef"]:
                m.setdefault("defaultBranchRef", {})["name"] = v["defaultBranchRef"].get("name")
            m["_source"] = os.path.basename(f)
    json.dump(meta, open(os.path.join(OUT, "repo-meta.json"), "w"), indent=0, sort_keys=True)

    stage2 = {}
    for q in ("pdf", "research"):
        for variant in ("merge", "merge2", "merge3"):
            g = os.path.join(RAW, "design-%s-%s-graphql.json" % (variant, q))
            fin = os.path.join(RAW, "design-%s-%s-final.json" % (variant, q))
            if not (os.path.exists(g) and os.path.exists(fin)):
                continue
            data = json.load(open(g))["data"]
            final = json.load(open(fin))
            for k, v in data.items():
                if k == "rateLimit" or not v:
                    continue
                oid = (v.get("folder") or {}).get("oid")
                cands = [r for r in final if r["repo"].lower() == v["nameWithOwner"].lower()
                         and (r.get("tree") == oid or len([x for x in final if x["repo"] == r["repo"]]) == 1)]
                if not cands:
                    continue
                key = cands[0]["repo"].lower() + "::" + cands[0]["folder"].lower()
                stage2[key] = {"repo": cands[0]["repo"], "folder": cands[0]["folder"], "answer": {
                    "nameWithOwner": v["nameWithOwner"],
                    "repositoryTopics": v.get("repositoryTopics"),
                    "defaultBranchRef": v.get("defaultBranchRef"),
                    "folder": {"__typename": "Tree", "oid": oid} if oid else None,
                    "md": v.get("md")}, "_source": os.path.basename(g)}
    json.dump(stage2, open(os.path.join(OUT, "stage2.json"), "w"), indent=0, sort_keys=True)

    cat = load("design-catalog-top60.json")
    seeds = {}
    for c in cat:
        s = seeds.setdefault(c["repo"], {"full_name": c["repo"], "stars": c["stars"], "archived": c["archived"],
                                         "fork": c["fork"], "default_branch": c["branch"], "tree_sha": c["tree_sha"],
                                         "truncated": c["truncated"], "etag": 'W/"fixture-%s"' % c["tree_sha"][:12],
                                         "folders": [], "extra": False})
        seg = c["folder"].split("/")[-1].lower() if c["folder"] else c["repo"].split("/")[-1].lower()
        words = re.split(r"[-_.\s]+", seg)
        if c["repo"].lower() == "anthropics/skills" or "pdf" in words or "research" in words or "commit" in words:
            s["folders"].append(c["folder"])
    catalog = {"schema": "skill-manager/catalog/1", "built_at": "2026-12-09T23:06:00+08:00",
               "built_at_epoch": 1796828760.0, "reason": "fixture from design-catalog-top60.json",
               "topics": [], "topic_etags": {}, "topic_cache": {}, "stats": {}, "notes": [],
               "seeds": sorted(seeds.values(), key=lambda s: -s["stars"])}
    json.dump(catalog, open(os.path.join(OUT, "catalog.json"), "w"), indent=0)

    with open(os.path.join(RAW, "design-url-test-output.jsonl"), encoding="utf-8") as f:
        url_rows = [json.loads(ln) for ln in f if ln.strip()]
    json.dump(url_rows, open(os.path.join(OUT, "url-resolve-recorded.json"), "w"), indent=1)
    print("fixtures written to", OUT)


if __name__ == "__main__":
    main()
