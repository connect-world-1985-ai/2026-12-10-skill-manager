"""UT-06 limiter, UT-07 retry, UT-19 401 handling and no credential reads."""
import ast
import json
import os
import unittest

from helpers import ROOT, Sandbox, read_text, read_bytes
from skillmgr import github as G
from skillmgr.errors import AuthError, GitHubError, RateLimited
from skillmgr.github import Client, Response
from skillmgr.state import State


def _starts(gh):
    return [c[5] for c in gh.calls if c[2] == "search/code"]


class UT06_Limiter(Sandbox):
    def client(self, store=True):
        st = State(self.state_dir, self.clock) if store else None
        return Client(self.gh, st, self.clock, self.clock.sleep)

    def test_spacing_7s(self):
        c = self.client()
        for p in range(1, 6):
            c.code_search("filename:SKILL.md path:skills/pdf", p)
        s = _starts(self.gh)
        gaps = [b - a for a, b in zip(s, s[1:])]
        self.assertTrue(all(g >= 7.0 for g in gaps), gaps)

    def test_batch_spacing_12s(self):
        c = self.client()
        c.limiter.batch = True
        for p in range(1, 4):
            c.code_search("filename:SKILL.md path:skills/pdf", p)
        s = _starts(self.gh)
        self.assertTrue(all(b - a >= 12.0 for a, b in zip(s, s[1:])))

    def test_batch_detected_from_second_query_within_a_minute(self):
        c = self.client()
        self.assertFalse(c.limiter.note_query())
        self.clock.advance(20)
        c2 = self.client()
        self.assertTrue(c2.limiter.note_query())
        self.clock.advance(200)
        c3 = self.client()
        self.assertFalse(c3.limiter.note_query())

    def test_window_max_9_in_60s(self):
        c = self.client()
        c.limiter.spacing["code_search"] = 0.0  # isolate the window rule
        for p in range(1, 13):
            c.code_search("filename:SKILL.md path:skills/pdf", p)
        s = _starts(self.gh)
        for i in range(len(s)):
            in_window = [t for t in s if s[i] <= t < s[i] + 60]
            self.assertLessEqual(len(in_window), 9)

    def test_persisted_across_commands(self):
        c = self.client()
        c.code_search("filename:SKILL.md path:skills/pdf", 1)
        self.clock.advance(1)
        c2 = self.client()  # a new process would load ratelimit.json
        c2.code_search("filename:SKILL.md path:skills/pdf", 2)
        s = _starts(self.gh)
        self.assertGreaterEqual(s[1] - s[0], 7.0)

    def test_headers_trusted_remaining_low(self):
        c = self.client()
        reset = int(self.clock() + 40)
        self.gh.scripted = [Response(200, {"X-RateLimit-Resource": "code_search", "X-RateLimit-Remaining": "1",
                                           "X-RateLimit-Reset": str(reset)}, json.dumps({"items": []}))]
        c.code_search("q1", 1)
        c.code_search("q2", 1)
        s = _starts(self.gh)
        self.assertGreaterEqual(s[1], reset + 1)

    def test_other_buckets_not_paced_like_code_search(self):
        c = self.client()
        c.rest("rate_limit", bucket="core")
        c.rest("rate_limit", bucket="core")
        self.assertEqual(self.clock.sleeps, [])


class UT07_Retry(Sandbox):
    def client(self):
        msgs = []
        c = Client(self.gh, State(self.state_dir, self.clock), self.clock, self.clock.sleep, notify=msgs.append)
        return c, msgs

    def ok(self):
        return Response(200, {"X-RateLimit-Resource": "core", "X-RateLimit-Remaining": "4000"}, json.dumps({"ok": 1}))

    def test_retry_after(self):
        c, msgs = self.client()
        self.gh.scripted = [Response(403, {"Retry-After": "5"}, json.dumps({"message": "slow down"})), self.ok()]
        r = c.rest("x")
        self.assertEqual(r.status, 200)
        self.assertIn(6.0, self.clock.sleeps)
        self.assertEqual(msgs, [G.SLOW_DOWN_MESSAGE])

    def test_remaining_zero_waits_until_reset(self):
        c, msgs = self.client()
        reset = int(self.clock() + 30)
        self.gh.scripted = [Response(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)},
                                     json.dumps({"message": "API rate limit exceeded"})), self.ok()]
        c.rest("x")
        self.assertGreaterEqual(self.clock(), reset + 1)

    def test_secondary_doubling_and_max_3_attempts(self):
        c, msgs = self.client()
        sec = Response(403, {}, json.dumps({"message": "You have exceeded a secondary rate limit."}))
        self.gh.scripted = [sec, sec, sec, self.ok()]
        with self.assertRaises(RateLimited) as cm:
            c.rest("x")
        self.assertEqual(self.clock.sleeps, [62.0, 124.0])
        self.assertEqual(len([x for x in self.gh.calls if x[2] == "x"]), 3)
        self.assertEqual(len(msgs), 1, "the slow-down message is said once only")
        self.assertIn("try again in about", cm.exception.message)

    def test_429_is_rate_limit(self):
        c, _ = self.client()
        self.gh.scripted = [Response(429, {}, json.dumps({"message": "Too many"})), self.ok()]
        self.assertEqual(c.rest("x").status, 200)
        self.assertEqual(self.clock.sleeps, [62.0])

    def test_plain_403_is_not_retried(self):
        c, _ = self.client()
        self.gh.scripted = [Response(403, {"X-RateLimit-Remaining": "4000"}, json.dumps({"message": "Resource not accessible"}))]
        with self.assertRaises(GitHubError) as cm:
            c.rest("x")
        self.assertNotIsInstance(cm.exception, RateLimited)
        self.assertEqual(self.clock.sleeps, [])

    def test_long_wait_is_not_slept(self):
        c, _ = self.client()
        reset = int(self.clock() + 3000)
        self.gh.scripted = [Response(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)}, b"{}")]
        with self.assertRaises(RateLimited) as cm:
            c.rest("x")
        self.assertEqual(self.clock.sleeps, [])
        self.assertIn("50 minutes", cm.exception.message)

    def test_network_backoff(self):
        c, _ = self.client()
        from skillmgr.errors import NetworkError
        calls = {"n": 0}

        class Flaky:
            def request(self, *a, **k):
                calls["n"] += 1
                if calls["n"] < 3:
                    raise NetworkError("down")
                return Response(200, {}, b"{}")
        c.backend = Flaky()
        self.assertEqual(c.rest("x").status, 200)
        self.assertEqual(self.clock.sleeps, [2.0, 6.0])

    def test_partial_results_kept_when_last_page_rate_limited(self):
        from skillmgr import search as S
        from helpers import fixture
        c, _ = self.client()
        sec = Response(403, {}, json.dumps({"message": "secondary rate limit"}))
        # third code search (page 2) keeps failing
        orig = self.gh.request

        def req(method, path, params=None, headers=None, body=None):
            if path == "search/code" and dict(params)["page"] == "2":
                self.gh.calls.append(("search", method, path, dict(params), None, self.clock()))
                return sec
            return orig(method, path, params, headers, body)
        self.gh.request = req
        meta = {}
        pool = S.gather("pdf", fixture("catalog.json"), c, False, meta)
        self.assertTrue(meta["incomplete"])
        self.assertGreater(len(pool), 0)


class UT19_AuthAndNoCredentials(Sandbox):
    def test_401_hands_back(self):
        self.install_catalog()
        self.gh.scripted = [Response(401, {}, json.dumps({"message": "Requires authentication"}))]
        code, out, err = self.run_cli("search", "pdf")
        self.assertEqual(code, 6)
        self.assertIn("hand this back to Mary", err)
        self.assertEqual(len([c for c in self.gh.calls if c[2] == "search/code"]), 1, "401 is not retried")

    def test_401_json(self):
        self.install_catalog()
        self.gh.scripted = [Response(401, {}, json.dumps({"message": "Requires authentication"}))]
        code, out, err = self.run_cli("search", "pdf", "--format", "json")
        d = json.loads(out)
        self.assertEqual(d["kind"], "auth")
        self.assertEqual(d["exit_code"], 6)

    def sources(self):
        files = [os.path.join(ROOT, "skill_manager.py")]
        pkg = os.path.join(ROOT, "skillmgr")
        files += [os.path.join(pkg, f) for f in sorted(os.listdir(pkg)) if f.endswith(".py")]
        return files

    def test_static_no_credential_access(self):
        banned = ["hosts.yml", "auth token", "GH_TOKEN", "GITHUB_TOKEN", "oauth_token", "auth status",
                  "keyring", ".netrc", "Authorization"]
        for f in self.sources():
            with open(f, encoding="utf-8") as fh:
                text = fh.read()
            for b in banned:
                self.assertNotIn(b, text, "%s mentions %r" % (f, b))

    def test_static_only_gh_is_executed(self):
        for f in self.sources():
            tree = ast.parse(read_text(f))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in ("system", "popen", "Popen", "run", "call",
                                                                     "check_output", "check_call", "startfile",
                                                                     "execv", "execvp", "spawnv"):
                    base = getattr(node.value, "id", "")
                    if base in ("os", "subprocess"):
                        self.assertTrue(f.endswith("github.py") and node.attr == "run",
                                        "%s uses %s.%s" % (f, base, node.attr))
        src = read_text(os.path.join(ROOT, "skillmgr", "github.py"))
        self.assertIn('args = [self.gh_path, "api"', src)

    def test_gh_args_never_auth(self):
        import subprocess
        seen = []
        real = subprocess.run

        def fake_run(args, **kw):
            seen.append(args)

            class P:
                returncode = 0
                stdout = b"HTTP/2.0 200 OK\nX-Ratelimit-Remaining: 9\n\n{}"
                stderr = b""
            return P()
        subprocess.run = fake_run
        old = os.environ.pop("SKILL_MANAGER_OFFLINE", None)
        try:
            b = G.GhBackend(gh_path="gh")
            b.request("GET", "search/code", [("q", "x")])
            b.request("POST", "graphql", None, None, "{}")
        finally:
            subprocess.run = real
            if old is not None:
                os.environ["SKILL_MANAGER_OFFLINE"] = old
        for a in seen:
            self.assertEqual(a[:2], ["gh", "api"])
            self.assertNotIn("auth", a)

    def test_log_has_no_token_patterns(self):
        self.install_catalog()
        self.run_cli("search", "pdf")
        with open(os.path.join(self.state_dir, "actions.log"), encoding="utf-8") as f:
            text = f.read()
        for pat in ("gho_", "ghp_", "github_pat_"):
            self.assertNotIn(pat, text)
        from skillmgr.util import redact
        self.assertEqual(redact("x ghp_abcdefghijklmnop y"), "x [redacted] y")

    def test_parse_include_output(self):
        st, h, body = G.parse_gh_include_output(b"HTTP/2.0 304 Not Modified\r\nEtag: W/\"a\"\r\n\r\n")
        self.assertEqual((st, h["etag"], body), (304, 'W/"a"', b""))


if __name__ == "__main__":
    unittest.main()
