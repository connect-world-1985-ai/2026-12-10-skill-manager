"""UT-10 URL parser and resolver; UT-11 pin = default-branch HEAD at selection."""
import json
import os
import unittest

from helpers import Sandbox, fixture, fixture_skills_repo
from fakegh import FakeRepo
from skillmgr import record as R
from skillmgr import urls as U
from skillmgr.errors import NeedsChoice, NotFound, UsageError
from skillmgr.github import Client


class UT10_UrlParser(unittest.TestCase):
    def p(self, url):
        x = U.parse_github_url(url)
        return (x.full_name, x.kind, "/".join(x.rest))

    def test_accepted_forms(self):
        self.assertEqual(self.p("https://github.com/anthropics/skills"), ("anthropics/skills", "root", ""))
        self.assertEqual(self.p("https://github.com/anthropics/skills/"), ("anthropics/skills", "root", ""))
        self.assertEqual(self.p("https://github.com/anthropics/skills.git"), ("anthropics/skills", "root", ""))
        self.assertEqual(self.p("github.com/anthropics/skills"), ("anthropics/skills", "root", ""))
        self.assertEqual(self.p("http://www.github.com/anthropics/skills?tab=readme#x"), ("anthropics/skills", "root", ""))
        self.assertEqual(self.p("https://github.com/anthropics/skills/tree/main/skills/pdf"),
                         ("anthropics/skills", "tree", "main/skills/pdf"))
        self.assertEqual(self.p("https://github.com/anthropics/skills/blob/main/skills/pdf/SKILL.md"),
                         ("anthropics/skills", "blob", "main/skills/pdf/SKILL.md"))
        self.assertEqual(self.p("https://github.com/anthropics/skills/tree/1780c5e/skills/pdf"),
                         ("anthropics/skills", "tree", "1780c5e/skills/pdf"))
        self.assertEqual(self.p("https://github.com/anthropics/skills/tree/cj/claude-api-resync/skills/claude-api"),
                         ("anthropics/skills", "tree", "cj/claude-api-resync/skills/claude-api"))
        self.assertEqual(self.p("https://raw.githubusercontent.com/anthropics/skills/main/skills/pdf/SKILL.md"),
                         ("anthropics/skills", "raw", "main/skills/pdf/SKILL.md"))
        self.assertEqual(self.p("https://raw.githubusercontent.com/o/r/refs/heads/dev/x/SKILL.md"),
                         ("o/r", "raw", "dev/x/SKILL.md"))
        self.assertEqual(self.p("https://github.com/o/r/tree/main/a%20b"), ("o/r", "tree", "main/a b"))

    def test_rejected_forms(self):
        bad = ["https://gitlab.com/o/r", "https://gist.github.com/o/abc", "https://github.com/anthropics/skills/pull/1",
               "https://github.com/o/r/issues/3", "https://github.com/o/r/releases/tag/v1", "https://github.com/o",
               "https://github.com/topics/agent-skills", "ftp://github.com/o/r", "https://user@github.com/o/r",
               "https://github.com:8443/o/r", "https://github.com/o/r/tree/main/../x", "https://evil.com/github.com/o/r",
               "https://github.com.evil.com/o/r", "https://raw.githubusercontent.com/o/r/main", "", "   ",
               "https://github.com/o/r/blob/main", "https://github.com/-bad/r"]
        for u in bad:
            with self.assertRaises(UsageError, msg=u):
                U.parse_github_url(u)

    def test_recorded_inputs_parse_like_the_design_prototype(self):
        for row in fixture("url-resolve-recorded.json"):
            if row.get("error"):
                if "unsupported" in row["error"]:
                    with self.assertRaises(UsageError):
                        U.parse_github_url(row["url"])
                continue
            x = U.parse_github_url(row["url"])
            if row["repo"].lower() == x.full_name.lower():
                self.assertEqual(x.full_name.lower(), row["repo"].lower())
            if x.kind != "root":
                folders = [U.folder_for(x.kind, p) for _, p in x.splits()]
                want = "" if row["path"] == "(root)" else row["path"]
                self.assertIn(want, folders, row["url"])


class UT10_Resolver(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo, self.c1, files = fixture_skills_repo("anthropics/skills", 1061953414)
        self.gh.add_repo(self.repo)
        self.repo.refs["cj/claude-api-resync"] = self.c1
        self.client = Client(self.gh, None, self.clock, self.clock.sleep)

    def r(self, url):
        return U.resolve(self.client, U.parse_github_url(url))

    def test_forms(self):
        base = "https://github.com/anthropics/skills"
        x = self.r(base)
        self.assertEqual((x["pin"], x["folder"], x["ref_kind"]), (self.c1, "", "default branch HEAD"))
        x = self.r(base + "/tree/main/skills/sm-test-beta")
        self.assertEqual((x["pin"], x["folder"]), (self.c1, "skills/sm-test-beta"))
        x = self.r(base + "/blob/main/skills/sm-test-beta/SKILL.md")
        self.assertEqual(x["folder"], "skills/sm-test-beta")
        x = self.r(base + "/tree/%s/skills/sm-test-beta" % self.c1)
        self.assertEqual((x["pin"], x["ref_kind"]), (self.c1, "commit"))
        x = self.r(base + "/tree/%s/skills/sm-test-beta" % self.c1[:7])
        self.assertEqual((x["pin"], x["ref_kind"]), (self.c1, "short commit"))
        x = self.r(base + "/tree/cj/claude-api-resync/skills/sm-test-beta")
        self.assertEqual((x["ref"], x["folder"]), ("cj/claude-api-resync", "skills/sm-test-beta"))
        x = self.r("https://raw.githubusercontent.com/anthropics/skills/main/skills/sm-test-gamma/SKILL.md")
        self.assertEqual(x["folder"], "skills/sm-test-gamma")
        self.assertEqual(self.gh.count("graphql"), 7)  # one GraphQL call per resolve

    def test_tag(self):
        self.repo.annotated_tags = {"v1.0": self.c1}
        x = self.r("https://github.com/anthropics/skills/tree/v1.0/skills/sm-test-alpha")
        self.assertEqual(x["pin"], self.c1)

    def test_renamed_and_missing(self):
        self.gh.renames["zeit/skills"] = "anthropics/skills"
        x = self.r("https://github.com/zeit/skills/tree/main/skills/sm-test-alpha")
        self.assertEqual(x["repo"], "anthropics/skills")
        self.assertIn("renamed to anthropics/skills", x["notes"])
        with self.assertRaises(NotFound):
            self.r("https://github.com/OLDNAME-NOT-REAL/none")
        with self.assertRaises(NotFound):
            self.r("https://github.com/anthropics/skills/tree/nobranch/skills/x")
        with self.assertRaises(NotFound):
            self.r("https://github.com/anthropics/skills/tree/main/skills/not-there")

    def test_ambiguous_split_asks(self):
        files2 = dict(self.repo.commits[self.c1]["files"])
        files2["b/skills/sm-test-alpha/SKILL.md"] = ("100644", b"---\nname: x\ndescription: y\n---\n")
        files2["skills/sm-test-alpha/SKILL.md"] = ("100644", b"---\nname: sm-test-alpha\ndescription: z\n---\n")
        c2 = self.repo.commit(files2, ref="a")
        self.repo.refs["a/b"] = self.c1
        self.repo.refs["main"] = self.c1
        # "a" + "b/skills/sm-test-alpha" and "a/b" + "skills/sm-test-alpha" both exist
        with self.assertRaises(NeedsChoice):
            self.r("https://github.com/anthropics/skills/tree/a/b/skills/sm-test-alpha")
        self.assertNotEqual(c2, self.c1)


class UT11_PinAtSelection(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo, self.c1, self.files = fixture_skills_repo()
        self.gh.add_repo(self.repo)
        self.install_catalog(extra_seed_repo=self.repo)
        self.make_cli_dirs("cursor", "claude", "codex")

    def test_search_selection_pins_head_at_selection(self):
        code, out, err = self.run_cli("search", "sm-test-alpha", "--format", "json")
        self.assertEqual(code, 0, err)
        rows = json.loads(out)["rows"]
        self.assertEqual(rows[0]["repo"], self.repo.full_name)
        self.assertEqual(rows[0]["match"], "exact")
        # HEAD moves after the search but before Raymond picks the number
        files2 = dict(self.files)
        files2["README.md"] = ("100644", b"commit 2\n")
        c2 = self.repo.commit(files2, ref="main")
        code, out, err = self.run_cli("install", "--cli", "cursor,claude,codex", "--result", "1", "--format", "json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertEqual(d["pinned_commit"], c2)
        for cli in ("cursor", "claude", "codex"):
            rec, prob = R.read(os.path.join(self.home, "." + cli, "skills", "sm-test-alpha"))
            self.assertIsNone(prob)
            self.assertEqual(rec["pinned_commit"], c2)
            self.assertEqual(rec["ref_kind"], "default branch HEAD at selection")

    def test_url_with_commit_pins_that_commit(self):
        files2 = dict(self.files)
        files2["skills/sm-test-alpha/SKILL.md"] = ("100644", b"---\nname: sm-test-alpha\ndescription: v2\n---\n")
        c2 = self.repo.commit(files2, ref="main")
        url = "https://github.com/%s/tree/%s/skills/sm-test-alpha" % (self.repo.full_name, self.c1)
        code, out, err = self.run_cli("install", "--cli", "codex", "--url", url, "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["pinned_commit"], self.c1)
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url",
                                      "https://github.com/%s/tree/main/skills/sm-test-alpha" % self.repo.full_name,
                                      "--format", "json")
        self.assertEqual(json.loads(out)["pinned_commit"], c2)

    def test_unshown_number_refused(self):
        self.run_cli("search", "sm-test-alpha")
        code, out, err = self.run_cli("install", "--cli", "cursor", "--result", "9")
        self.assertEqual(code, 2)

    def test_repo_root_url_with_many_skills_asks(self):
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url",
                                      "https://github.com/%s" % self.repo.full_name, "--format", "json")
        self.assertEqual(code, 7)
        d = json.loads(out)
        self.assertEqual(len(d["choices"]), 6)
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", "https://github.com/%s" % self.repo.full_name,
                                      "--skill", "sm-test-zeta", "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["pinned_commit"], self.c1)
        self.assertEqual(json.loads(out)["folder_path"], "skills/sm-test-zeta")


if __name__ == "__main__":
    unittest.main()
