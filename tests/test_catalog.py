"""UT-08 catalog refresh with ETag (304 handled) and UT-09 the one-week age gate."""
import json
import os
import unittest

from helpers import Sandbox, fixture, fixture_skills_repo, read_bytes
from skillmgr import catalog as C
from skillmgr.errors import AuthError, CatalogRefreshFailed, RateLimited
from skillmgr.github import Client, Response
from skillmgr.state import State


def seed_trees(gh):
    cat = fixture("catalog.json")
    folders = {s["full_name"].lower(): s["folders"] for s in cat["seeds"]}
    for t in fixture("topic-search.json"):
        for i in t["items"]:
            k = i["full_name"].lower()
            fl = folders.get(k) or ["skills/example-%d" % (len(k) % 7)]
            gh.catalog_trees[k] = {"etag": 'W/"tree-%s"' % k, "body": {
                "sha": "a" * 40, "truncated": False,
                "tree": [{"path": (f + "/SKILL.md") if f else "SKILL.md", "type": "blob", "mode": "100644", "sha": "b" * 40}
                         for f in fl] + [{"path": "README.md", "type": "blob", "mode": "100644", "sha": "c" * 40}]}}


class UT08_CatalogRefresh(Sandbox):
    def setUp(self):
        super().setUp()
        seed_trees(self.gh)
        self.state = State(self.state_dir, self.clock)
        self.client = Client(self.gh, self.state, self.clock, self.clock.sleep)

    def test_build_then_304(self):
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(len([s for s in cat["seeds"] if not s["extra"]]), C.SEED_COUNT)
        self.assertTrue(any(s["full_name"] == "anthropics/skills" for s in cat["seeds"]))
        self.assertFalse(any(s["fork"] for s in cat["seeds"]))
        stars = [s["stars"] for s in cat["seeds"]]
        self.assertEqual(stars, sorted(stars, reverse=True))
        first = cat["stats"]
        self.assertEqual(first["not_modified"], 0)
        n_tree_calls = len([c for c in self.gh.calls if "/git/trees/" in c[2]])
        self.clock.advance(3600)
        cat2 = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat2["stats"]["not_modified"], C.SEED_COUNT)
        tree_calls2 = [c for c in self.gh.calls if "/git/trees/" in c[2]][n_tree_calls:]
        self.assertEqual(len(tree_calls2), C.SEED_COUNT)
        self.assertEqual({s["full_name"]: s["folders"] for s in cat2["seeds"]},
                         {s["full_name"]: s["folders"] for s in cat["seeds"]})

    def test_conditional_header_sent(self):
        C.refresh(self.client, self.state, self.clock())
        sent = []
        orig = self.gh.request

        def spy(method, path, params=None, headers=None, body=None):
            sent.append((path, dict(headers or {})))
            return orig(method, path, params, headers, body)
        self.gh.request = spy
        C.refresh(self.client, self.state, self.clock())
        trees = [h for p, h in sent if "/git/trees/" in p]
        self.assertTrue(trees and all("If-None-Match" in h for h in trees))
        topics = [h for p, h in sent if p == "search/repositories"]
        self.assertTrue(topics and all("If-None-Match" in h for h in topics))

    def test_tree_spacing_1s_and_code_search_untouched(self):
        C.refresh(self.client, self.state, self.clock())
        self.assertEqual(len([c for c in self.gh.calls if c[2] == "search/code"]), 0)
        ts = [c[5] for c in self.gh.calls if "/git/trees/" in c[2]]
        self.assertTrue(all(b - a >= 1.0 for a, b in zip(ts, ts[1:])))

    def test_extra_seed_included(self):
        repo, c1, _ = fixture_skills_repo()
        self.gh.add_repo(repo)
        self.state.write_extra_seeds([repo.full_name])
        cat = C.refresh(self.client, self.state, self.clock())
        s = [x for x in cat["seeds"] if x["full_name"] == repo.full_name][0]
        self.assertTrue(s["extra"])
        self.assertEqual(len(s["folders"]), 6)

    def test_budget_guard_keeps_old_catalog(self):
        C.refresh(self.client, self.state, self.clock())
        before = read_bytes(os.path.join(self.state_dir, "catalog.json"))
        self.gh.rate["core"]["remaining"] = 100
        with self.assertRaises(RateLimited):
            C.refresh(self.client, self.state, self.clock())
        self.assertEqual(read_bytes(os.path.join(self.state_dir, "catalog.json")), before)

    # ---- F1: refresh failures must never be saved as a fresh catalog
    def _fail_trees(self, status, first_n=None, only=None):
        """Make tree calls answer `status` (for the first N distinct repos, or the named ones)."""
        orig = self.gh.request
        seen = []

        def req(method, path, params=None, headers=None, body=None):
            if "/git/trees/" in path:
                repo = path.split("/")[1] + "/" + path.split("/")[2]
                if repo not in seen:
                    seen.append(repo)
                if (first_n is None or seen.index(repo) < first_n) and (only is None or repo.lower() in only):
                    self.gh.calls.append(("core", method, path, {}, None, self.clock()))
                    return Response(status, {"x-ratelimit-remaining": "4000", "x-ratelimit-resource": "core"}, b'{"message":"x"}')
            return orig(method, path, params, headers, body)
        self.gh.request = req

    def _old_catalog(self):
        C.refresh(self.client, self.state, self.clock())
        self.clock.advance(8 * 86400)
        return read_bytes(os.path.join(self.state_dir, "catalog.json"))

    def test_f1_401_is_reraised_and_nothing_saved(self):
        before = self._old_catalog()
        self._fail_trees(401, first_n=1)
        with self.assertRaises(AuthError):
            C.refresh(self.client, self.state, self.clock())
        self.assertEqual(read_bytes(os.path.join(self.state_dir, "catalog.json")), before)

    def test_f1_401_exit_code_6_from_command_and_from_search(self):
        self._old_catalog()
        self._fail_trees(401, first_n=1)
        code, out, err = self.run_cli("catalog", "refresh")
        self.assertEqual(code, 6, err)
        self.assertIn("Mary", err)
        code, out, err = self.run_cli("search", "pdf")
        self.assertEqual(code, 6, "search must not swallow a 401 during its catalog refresh")

    def test_f1_over_10_percent_non_404_failures_keep_old_catalog(self):
        before = self._old_catalog()
        n_fail = int(C.SEED_COUNT * 0.10) + 1  # 7 of 60 is more than 10%
        self._fail_trees(502, first_n=n_fail)
        with self.assertRaises(CatalogRefreshFailed) as cm:
            C.refresh(self.client, self.state, self.clock())
        self.assertIn("%d of %d" % (n_fail, C.SEED_COUNT), cm.exception.message)
        self.assertIn("kept the old catalog", cm.exception.message)
        self.assertEqual(read_bytes(os.path.join(self.state_dir, "catalog.json")), before, "old file, old built_at")
        code, out, err = self.run_cli("catalog", "refresh")
        self.assertEqual(code, 4)
        self.assertIn("kept the old catalog", err)
        self.assertEqual(read_bytes(os.path.join(self.state_dir, "catalog.json")), before)

    def test_f1_up_to_10_percent_failures_still_saved(self):
        self._old_catalog()
        self._fail_trees(502, first_n=int(C.SEED_COUNT * 0.10))  # exactly 6 of 60 = 10%: allowed
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat["stats"]["errors"], 6)
        self.assertEqual(len(cat["seeds"]), C.SEED_COUNT, "failed seeds keep their previous entry")

    def test_f1_404_failures_keep_old_behaviour(self):
        self._old_catalog()
        self._fail_trees(404, first_n=20)  # a third of the seeds gone: still saved, as before
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat["stats"]["errors"], 20)

    def test_f1_first_build_mostly_failed_is_not_saved(self):
        self._fail_trees(502)
        with self.assertRaises(CatalogRefreshFailed) as cm:
            C.refresh(self.client, self.state, self.clock())
        self.assertIn("No catalog was saved", cm.exception.message)
        self.assertFalse(os.path.exists(os.path.join(self.state_dir, "catalog.json")))

    def test_f1_search_falls_back_to_old_catalog_on_partial_failure(self):
        before = self._old_catalog()
        self._fail_trees(502, first_n=10)
        code, out, err = self.run_cli("search", "pdf", "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertIn("used the older one", err)
        self.assertEqual(read_bytes(os.path.join(self.state_dir, "catalog.json")), before)


    # ---- cut-short / unreadable tree bodies are a failed read of one repository, never an internal error
    def _damage_trees(self, damage, bad_calls=None, only=None, first_n=None):
        """Damage the body of 200 tree answers. `bad_calls`: damage only the first N calls per repo
        (None = every call). `only`: lower-case repo names; `first_n`: only the first N distinct repos."""
        orig = self.gh.request
        seen, per_repo = [], {}

        def req(method, path, params=None, headers=None, body=None):
            if "/git/trees/" not in path:
                return orig(method, path, params, headers, body)
            repo = (path.split("/")[1] + "/" + path.split("/")[2]).lower()
            if repo not in seen:
                seen.append(repo)
            hit = (only is None or repo in only) and (first_n is None or seen.index(repo) < first_n)
            if hit:  # this repository "changed": no 304, a full 200 body comes back, and it gets damaged
                headers = {k: v for k, v in (headers or {}).items() if k != "If-None-Match"}
            resp = orig(method, path, params, headers, body)
            per_repo[repo] = per_repo.get(repo, 0) + 1
            if hit and resp.status == 200 and (bad_calls is None or per_repo[repo] <= bad_calls):
                resp.body = damage(resp.body)
            return resp
        self.gh.request = req
        self.tree_attempts = per_repo

    @staticmethod
    def _cut(body):
        return body[:len(body) // 2]

    def test_truncated_tree_keeps_previous_entry_and_continues(self):
        before = self._old_catalog()
        old = json.loads(before)
        victim = old["seeds"][3]["full_name"]
        self._damage_trees(self._cut, only={victim.lower()})
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat["stats"]["errors"], 1)
        self.assertEqual(len(cat["seeds"]), C.SEED_COUNT, "the failed seed keeps its previous entry")
        kept = [s for s in cat["seeds"] if s["full_name"] == victim][0]
        prev = [s for s in old["seeds"] if s["full_name"] == victim][0]
        self.assertEqual(kept["folders"], prev["folders"])
        self.assertEqual(kept["etag"], prev["etag"])
        self.assertTrue(any(victim in n for n in cat["notes"]))
        self.assertEqual(self.tree_attempts[victim.lower()], 3, "same attempt limit as network failures")
        slept = self.client.limiter.slept
        self.assertIn(2.0, slept, "same 2 s back-off as network failures")
        self.assertIn(6.0, slept, "same 6 s back-off as network failures")

    def test_truncated_tree_never_an_internal_error_from_the_command(self):
        self._old_catalog()
        self._damage_trees(self._cut, only={"anthropics/skills"})
        code, out, err = self.run_cli("catalog", "refresh")
        self.assertEqual(code, 0, err)
        self.assertNotIn("Internal error", err)
        self.assertNotIn("JSONDecodeError", err + out)

    def test_bad_utf8_empty_and_non_object_body_count_as_failed_reads(self):
        cases = {"bad-utf8": lambda b: b[:20] + b"\xff\xfe" + b[20:], "empty": lambda b: b"", "not-an-object": lambda b: b"[]"}
        for name, damage in cases.items():
            with self.subTest(case=name):
                self.setUp()
                try:
                    self._old_catalog()
                    self._damage_trees(damage, only={"anthropics/skills"})
                    cat = C.refresh(self.client, self.state, self.clock())
                    self.assertEqual(cat["stats"]["errors"], 1)
                    self.assertEqual(len(cat["seeds"]), C.SEED_COUNT)
                finally:
                    self.tearDown()

    def test_truncated_tree_retry_succeeds_on_later_attempt(self):
        self._old_catalog()
        self._damage_trees(self._cut, bad_calls=2, only={"anthropics/skills"})
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat["stats"]["errors"], 0)
        self.assertEqual(self.tree_attempts["anthropics/skills"], 3)
        s = [x for x in cat["seeds"] if x["full_name"] == "anthropics/skills"][0]
        self.assertTrue(s["folders"])
        self.assertEqual(cat["notes"], [])

    def test_truncated_tree_first_build_without_previous_entry_skips_seed(self):
        self._damage_trees(self._cut, only={"anthropics/skills"})
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat["stats"]["errors"], 1)
        self.assertEqual(len(cat["seeds"]), C.SEED_COUNT - 1)
        self.assertFalse(any(s["full_name"] == "anthropics/skills" for s in cat["seeds"]))

    def test_truncated_tree_over_10_percent_keeps_old_catalog(self):
        before = self._old_catalog()
        n_fail = int(C.SEED_COUNT * 0.10) + 1
        self._damage_trees(self._cut, first_n=n_fail)
        with self.assertRaises(CatalogRefreshFailed) as cm:
            C.refresh(self.client, self.state, self.clock())
        self.assertIn("%d of %d" % (n_fail, C.SEED_COUNT), cm.exception.message)
        self.assertEqual(read_bytes(os.path.join(self.state_dir, "catalog.json")), before)
        code, out, err = self.run_cli("catalog", "refresh")
        self.assertEqual(code, 4, err)
        self.assertIn("kept the old catalog", err)

    def test_truncated_tree_up_to_10_percent_still_saved(self):
        self._old_catalog()
        self._damage_trees(self._cut, first_n=int(C.SEED_COUNT * 0.10))
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat["stats"]["errors"], 6)
        self.assertEqual(len(cat["seeds"]), C.SEED_COUNT)

    def test_valid_tree_and_304_unchanged_by_the_check(self):
        cat = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat["stats"]["errors"], 0)
        self.assertEqual(len([c for c in self.gh.calls if "/git/trees/" in c[2]]), C.SEED_COUNT, "one call per seed")
        self.clock.advance(3600)
        cat2 = C.refresh(self.client, self.state, self.clock())
        self.assertEqual(cat2["stats"]["not_modified"], C.SEED_COUNT)
        self.assertEqual(cat2["stats"]["errors"], 0)

    def test_truncated_topic_search_is_a_clean_github_error(self):
        orig = self.gh.request

        def req(method, path, params=None, headers=None, body=None):
            resp = orig(method, path, params, headers, body)
            if path == "search/repositories" and resp.status == 200:
                resp.body = resp.body[:len(resp.body) // 2]
            return resp
        self.gh.request = req
        code, out, err = self.run_cli("catalog", "refresh")
        self.assertEqual(code, 4, err)
        self.assertNotIn("Internal error", err)

    def test_truncated_tree_marked(self):
        self.gh.catalog_trees["anthropics/skills"]["body"]["truncated"] = True
        cat = C.refresh(self.client, self.state, self.clock())
        s = [x for x in cat["seeds"] if x["full_name"] == "anthropics/skills"][0]
        self.assertTrue(s["truncated"])
        self.assertEqual(cat["stats"]["truncated"], 1)


class UT09_AgeGate(Sandbox):
    def test_pure_rule(self):
        now = 2000000000.0
        week = 7 * 86400
        self.assertTrue(C.needs_refresh(None, now))
        self.assertTrue(C.needs_refresh({"built_at_epoch": now - week - 1}, now))
        self.assertFalse(C.needs_refresh({"built_at_epoch": now - week}, now))
        self.assertFalse(C.needs_refresh({"built_at_epoch": now - 6 * 86400}, now))
        self.assertTrue(C.needs_refresh({"built_at": "2026-01-01T00:00:00+08:00"}, now))

    def test_search_refreshes_stale_catalog_first(self):
        seed_trees(self.gh)
        self.install_catalog(age_days=7.01)
        code, out, err = self.run_cli("search", "pdf")
        self.assertEqual(code, 0, err)
        self.assertIn("Refreshing the skill catalog first", err)
        self.assertGreater(len([c for c in self.gh.calls if c[2] == "search/repositories"]), 0)
        first_tree = min(i for i, c in enumerate(self.gh.calls) if "/git/trees/" in c[2])
        first_cs = min(i for i, c in enumerate(self.gh.calls) if c[2] == "search/code")
        self.assertLess(first_tree, first_cs, "refresh happens before the search")
        cat = json.loads(read_bytes(os.path.join(self.state_dir, "catalog.json")))
        self.assertEqual(cat["reason"], "older than a week")

    def test_fresh_catalog_not_refreshed(self):
        self.install_catalog(age_days=7.0)
        code, out, err = self.run_cli("search", "pdf")
        self.assertEqual(code, 0, err)
        self.assertEqual(len([c for c in self.gh.calls if c[2] == "search/repositories"]), 0)
        self.assertEqual(len([c for c in self.gh.calls if "/git/trees/" in c[2]]), 0)

    def test_status_command(self):
        self.install_catalog(age_days=2)
        code, out, err = self.run_cli("catalog", "status", "--format", "json")
        d = json.loads(out)
        self.assertFalse(d["stale"])
        self.assertTrue(d["contains_anthropics_skills"])
        self.assertEqual(self.gh.calls, [])


if __name__ == "__main__":
    unittest.main()
