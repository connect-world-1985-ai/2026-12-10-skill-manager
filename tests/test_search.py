"""UT-01..UT-05 and UT-20: query, gate, collapse, sort, paging, spoken output."""
import json
import random
import re
import unittest

from helpers import Sandbox, fixture
from skillmgr import output as O
from skillmgr import search as S
from skillmgr.errors import UsageError
from skillmgr.github import Client

EXPECTED_PDF_TOP5 = ["anthropics/skills", "nexu-io/open-design", "ComposioHQ/awesome-claude-skills",
                     "davila7/claude-code-templates", "spinabot/brigade"]


class UT01_Slugify(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(S.slugify("PDF"), "pdf")
        self.assertEqual(S.slugify("  Git Commit  "), "git-commit")
        self.assertEqual(S.slugify("git_commit"), "git-commit")
        self.assertEqual(S.slugify("git  --  commit"), "git-commit")
        self.assertEqual(S.slugify("next.js"), "next.js")
        self.assertEqual(S.slugify("pdf!!"), "pdf")
        self.assertEqual(S.slugify("sm-test-alpha"), "sm-test-alpha")

    def test_length_cap(self):
        s = S.slugify("a" * 300)
        self.assertLessEqual(len(s), S.SLUG_MAX)
        s2 = S.slugify(" ".join(["word"] * 40))
        self.assertLessEqual(len(s2), S.SLUG_MAX)
        self.assertFalse(s2.endswith("-"))

    def test_rejects_empty(self):
        for q in ("", "   ", "!!!", "\u2603"):
            with self.assertRaises(UsageError):
                S.slugify(q)

    def test_query_plan_uses_slug(self):
        plan = S.code_search_plan(S.slugify("Git Commit"))
        self.assertEqual(plan, [("filename:SKILL.md path:skills/git-commit", 1), ("filename:SKILL.md path:git-commit", 1),
                                ("filename:SKILL.md path:skills/git-commit", 2)])
        self.assertEqual(len(S.code_search_plan("pdf", deeper=True)), 5)


class UT02_TierGate(unittest.TestCase):
    def test_tiers(self):
        t = S.tier_for
        self.assertEqual(t("skills/pdf", "a/b", "pdf"), 1)
        self.assertEqual(t("document-skills/PDF", "a/b", "pdf"), 1)
        self.assertEqual(t("make-pdf", "a/b", "pdf"), 2)
        self.assertEqual(t("skills/pdf-size", "a/b", "pdf"), 2)
        self.assertEqual(t("minimax_pdf", "a/b", "pdf"), 2)
        self.assertIsNone(t("skills/pdfs", "a/b", "pdf"))
        self.assertIsNone(t("pdftools", "a/b", "pdf"))
        self.assertIsNone(t("skills/pdf/extra", "a/b", "pdf"))  # only the last segment counts
        self.assertEqual(t("", "someone/pdf", "pdf"), 1)  # repo-root SKILL.md uses the repo name
        self.assertEqual(t("skills/git-commit", "a/b", "git-commit"), 1)
        self.assertEqual(t("skills/git-commit-helper", "a/b", "git-commit"), 2)
        self.assertIsNone(t("skills/commit-git", "a/b", "git-commit"))

    def test_exact_case_filename_filter(self):
        items = [{"name": "SKILL.md", "path": "skills/pdf/SKILL.md", "repository": {"full_name": "a/b"}},
                 {"name": "skill.md", "path": "skills/pdf/skill.md", "repository": {"full_name": "c/d"}},
                 {"name": "SKILL.md", "path": "SKILL.md", "repository": {"full_name": "e/pdf"}},
                 {"name": "SKILL.md", "path": "x/SKILL.md", "repository": {"full_name": "f/g", "fork": True}}]
        self.assertEqual(S.code_items_to_candidates(items), [("a/b", "skills/pdf"), ("e/pdf", "")])

    def test_gate_on_recorded_data(self):
        cat = fixture("catalog.json")
        pool = S.gather("pdf", cat, None)
        tiers = {c["tier"] for c in pool.values()}
        self.assertEqual(tiers, {1, 2})
        for c in pool.values():
            seg = S.last_segment(c["folder"], c["repo"]).lower()
            self.assertTrue(seg == "pdf" if c["tier"] == 1 else "pdf" in S.words(seg))


class UT03_Collapse(unittest.TestCase):
    def test_one_row_per_repo(self):
        pool = {}
        for folder, tier in (("skills/pdf", 1), ("skills/make-pdf", 2), ("deep/a/pdf", 1), ("pdf-size", 2)):
            pool["r::" + folder] = {"repo": "o/r", "folder": folder, "tier": tier, "lanes": ["code"]}
        pool["x::pdf"] = {"repo": "o/x", "folder": "pdf", "tier": 1, "lanes": ["catalog"]}
        rows = S.collapse(pool)
        self.assertEqual(len(rows), 2)
        r = [x for x in rows if x["repo"] == "o/r"][0]
        self.assertEqual(r["folder"], "skills/pdf")  # exact before related, then shallower
        self.assertEqual(r["more_in_repo"], 3)

    def test_recorded_pipeline_has_unique_repos(self):
        sb = _pipeline("pdf")
        rows = sb["rows"]
        repos = [r["repo"].lower() for r in rows]
        self.assertEqual(len(repos), len(set(repos)))
        top = {r["repo"]: r for r in rows[:5]}
        self.assertGreaterEqual(top["nexu-io/open-design"]["more_in_repo"], 1)
        self.assertGreaterEqual(top["davila7/claude-code-templates"]["more_in_repo"], 1)


class UT04_DeterministicSort(unittest.TestCase):
    def test_order(self):
        rows = [
            {"repo": "b/r", "folder": "pdf", "tier": 1, "stars": 10, "forks": 1, "folder_date": "2026-01-01T00:00:00Z"},
            {"repo": "a/r", "folder": "pdf", "tier": 1, "stars": 10, "forks": 1, "folder_date": "2026-01-01T00:00:00Z"},
            {"repo": "c/r", "folder": "pdf", "tier": 1, "stars": 10, "forks": 1, "folder_date": "2026-06-01T00:00:00Z"},
            {"repo": "d/r", "folder": "pdf", "tier": 1, "stars": 10, "forks": 5, "folder_date": None},
            {"repo": "e/r", "folder": "pdf", "tier": 1, "stars": 99, "forks": 0, "folder_date": None},
            {"repo": "f/r", "folder": "make-pdf", "tier": 2, "stars": 99999, "forks": 9, "folder_date": None},
            {"repo": "a/r", "folder": "zz/pdf", "tier": 1, "stars": 10, "forks": 1, "folder_date": "2026-01-01T00:00:00Z"},
        ]
        want = ["e/r", "d/r", "c/r", "a/r:pdf", "a/r:zz/pdf", "b/r", "f/r"]
        for seed in range(25):
            random.Random(seed).shuffle(rows)
            got = [r["repo"] + (":" + r["folder"] if r["repo"] == "a/r" else "") for r in S.sort_rows(rows)]
            self.assertEqual(got, want)

    def test_related_never_above_exact(self):
        rows = _pipeline("research")["rows"]
        seen_related = False
        for r in rows:
            if r["tier"] == 2:
                seen_related = True
            self.assertFalse(seen_related and r["tier"] == 1)


def _pipeline(query):
    sb = Sandbox("run")
    sb.setUp()
    try:
        client = Client(sb.gh, None, sb.clock, sb.clock.sleep)
        cat = fixture("catalog.json")
        rows, meta = S.run_search(query, client, cat)
        return {"rows": rows, "meta": meta, "calls": list(sb.gh.calls), "counts": dict(client.counts)}
    finally:
        sb.tearDown()


class UT05_FiveRowsAndMore(Sandbox):
    def test_recorded_pdf_top5_and_more(self):
        self.install_catalog()
        code, out, err = self.run_cli("search", "pdf", "--format", "json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertEqual(len(d["rows"]), 5)
        self.assertEqual([r["repo"] for r in d["rows"]], EXPECTED_PDF_TOP5)
        self.assertTrue(all(r["match"] == "exact" for r in d["rows"]))
        self.assertEqual(d["api_calls"].get("code_search"), 3)
        stars = [r["stars"] for r in d["rows"]]
        self.assertEqual(stars, sorted(stars, reverse=True))
        calls_before = len(self.gh.calls)
        code, out2, err = self.run_cli("search", "--more", "--format", "json")
        self.assertEqual(code, 0, err)
        d2 = json.loads(out2)
        self.assertEqual([r["number"] for r in d2["rows"]], [6, 7, 8, 9, 10])
        self.assertEqual(len(self.gh.calls), calls_before, "more must not call GitHub")
        self.assertEqual(d2["api_calls"], {})
        repos = [r["repo"] for r in d["rows"] + d2["rows"]]
        self.assertEqual(len(repos), len(set(repos)))

    def test_spoken_has_five_numbers(self):
        self.install_catalog()
        code, out, err = self.run_cli("search", "research")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(re.findall(r"^Number \d+:", out, re.M)), 5)
        self.assertIn(O.CLOSING_LINE, out)

    def test_empty_result(self):
        self.install_catalog()
        code, out, err = self.run_cli("search", "zzqqxxnotreal123")
        self.assertEqual(code, 0, err)
        self.assertIn("found no skills", out)
        self.assertIn("paste a GitHub address", out)

    def test_fewer_than_five(self):
        rows = [{"repo": "a/b", "folder": "x", "tier": 1, "stars": 1}]
        self.assertEqual(S.page(rows, 0)[0], rows)


class UT20_SpokenFormat(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(O.spoken_number(206214), "206 thousand")
        self.assertEqual(O.spoken_number(111671), "112 thousand")
        self.assertEqual(O.spoken_number(10000), "10 thousand")
        self.assertEqual(O.spoken_number(9960), "10 thousand")
        self.assertEqual(O.spoken_number(2252), "2.3 thousand")
        self.assertEqual(O.spoken_number(1000), "1 thousand")
        self.assertEqual(O.spoken_number(943), "943")
        self.assertEqual(O.spoken_number(0), "0")

    def test_date(self):
        self.assertEqual(O.spoken_date("2026-11-14T15:16:42Z"), "November 14, 2026")
        self.assertIsNone(O.spoken_date(None))

    def test_lines(self):
        rows = [
            {"repo": "anthropics/skills", "folder": "skills/pdf", "tier": 1, "stars": 206214,
             "folder_date": "2026-11-14T15:16:42Z", "more_in_repo": 0},
            {"repo": "garrytan/gstack", "folder": "make-pdf", "tier": 2, "stars": 143007,
             "folder_date": "2026-10-01T00:00:00Z", "more_in_repo": 2},
            {"repo": "o/old_repo", "folder": "pdf", "tier": 1, "stars": 1, "archived": True,
             "pushed_at": "2025-01-02T00:00:00Z"},
        ] + [{"repo": "x/y%d" % i, "folder": "pdf", "tier": 1, "stars": 5} for i in range(4)]
        text = O.spoken(rows, 0, {"slug": "pdf"}, len(rows))
        lines = text.splitlines()
        self.assertEqual(len(lines), 6)  # max 5 result sentences + closing line
        self.assertEqual(lines[-1], O.CLOSING_LINE)
        self.assertEqual(lines[0], "Number 1: pdf, from anthropics, skills, 206 thousand stars, last changed November 14, 2026.")
        self.assertIn("make pdf, related, not an exact name match", lines[1])
        self.assertIn("with 2 other matching skills in the same repository", lines[1])
        self.assertIn("from o, old repo, 1 star", lines[2])
        self.assertIn("warning, the repository is archived", lines[2])
        self.assertIn("last changed January 2, 2025", lines[2])
        for ln in lines[:-1]:
            self.assertTrue(ln.endswith("."))
            self.assertEqual(ln.count(". "), 0, ln)
            body = ln.split(":", 1)[1]
            for sym in ("\u2b50", "/", "#", "*", "|", ":", "@", "_"):
                self.assertNotIn(sym, body, ln)
            self.assertNotIn("_", ln)

    def test_more_page_numbers_continue(self):
        rows = [{"repo": "x/y%d" % i, "folder": "pdf", "tier": 1, "stars": 5} for i in range(5)]
        text = O.spoken(rows, 5, {"slug": "pdf"}, 10)
        self.assertTrue(text.startswith("Number 6:"))

    def test_incomplete_notice(self):
        rows = [{"repo": "x/y", "folder": "pdf", "tier": 1, "stars": 5}]
        self.assertIn("may be incomplete", O.spoken(rows, 0, {"slug": "pdf", "incomplete": True}, 1))


if __name__ == "__main__":
    unittest.main()
