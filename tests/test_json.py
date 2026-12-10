"""UT-21 JSON output schemas for every command (and the D-M1 'found by' rule)."""
import json
import os
import unittest

from helpers import Sandbox, fixture_skills_repo
from skillmgr import output as O

URL = "https://github.com/connect-world-1985-ai/2026-12-10-skill-manager-test-skills/tree/main/skills/"


class UT21_JsonSchemas(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo, self.c1, _ = fixture_skills_repo()
        self.gh.add_repo(self.repo)
        self.install_catalog(extra_seed_repo=self.repo)
        self.make_cli_dirs("cursor", "claude", "codex")

    def j(self, *argv):
        code, out, err = self.run_cli(*argv)
        d = json.loads(out)
        self.assertEqual(O.validate(d), [], (argv, d))
        return code, d

    def test_all_commands(self):
        code, d = self.j("search", "pdf", "--format", "json")
        self.assertEqual(d["schema"], "skill-manager/search/1")
        self.assertTrue(all(r["found_by"] for r in d["rows"]))
        self.j("search", "--more", "--format", "json")
        code, d = self.j("install", "--cli", "cursor,codex", "--url", URL + "sm-test-alpha", "--format", "json")
        self.assertEqual(code, 0)
        self.j("list", "--format", "json")
        self.j("check", "--format", "json")
        code, d = self.j("uninstall", "--cli", "cursor", "--name", "sm-test-alpha", "--format", "json")
        self.assertTrue(d["dry_run"])
        code, d = self.j("install", "--cli", "cursor", "--url", "https://gitlab.com/o/r", "--format", "json")
        self.assertEqual((code, d["kind"]), (2, "usage"))

    def test_found_by_only_in_json(self):
        code, out, err = self.run_cli("search", "pdf", "--format", "table")
        self.assertNotIn("Found by", out)
        self.assertNotIn("catalog", out)
        code, out, err = self.run_cli("search", "pdf")
        self.assertNotIn("catalog", out.lower())

    def test_validator_catches_problems(self):
        self.assertTrue(O.validate({"schema": "skill-manager/list/1", "home": "/h", "entries": [{"cli": "x"}],
                                    "notes": []}))
        self.assertTrue(O.validate({"schema": "nope"}))
        bad_row = {"number": 1, "skill": "a", "repo": "o/r", "folder": "a", "match": "fuzzy", "stars": 1, "forks": 0,
                   "more_in_repo": 0, "archived": False, "copies": 1, "topics": [], "found_by": [], "url": "u"}
        self.assertTrue(O.validate(bad_row, "search-row"))


if __name__ == "__main__":
    unittest.main()
