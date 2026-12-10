"""UT-14 list labels, UT-15 upgrade check logic, UT-16 uninstall guards."""
import json
import os
import unittest

from helpers import Sandbox, fixture_skills_repo, read_text
from skillmgr import inventory as INV
from skillmgr import record as R

URL = "https://github.com/connect-world-1985-ai/2026-12-10-skill-manager-test-skills/tree/main/skills/"
MD = b"---\nname: %s\ndescription: d\n---\n"


def mkskill(path, name=None):
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "SKILL.md"), "wb") as f:
        f.write(MD % (name or os.path.basename(path)).encode())


def can_symlink(tmp):
    try:
        os.symlink(tmp, os.path.join(tmp, ".probe-link"))
        os.unlink(os.path.join(tmp, ".probe-link"))
        return True
    except (OSError, NotImplementedError):
        return False


class Base(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo, self.c1, self.files = fixture_skills_repo()
        self.gh.add_repo(self.repo)
        self.make_cli_dirs("cursor", "claude", "codex")
        h = self.home
        mkskill(os.path.join(h, ".cursor", "skills-cursor", "create-skill"))
        mkskill(os.path.join(h, ".claude", "skills", "synced", "org_acct", "docx"))
        mkskill(os.path.join(h, ".claude", "skills", "synced", "org_acct", "pdf"))
        mkskill(os.path.join(h, ".claude", "skills", ".trash", "old"))
        mkskill(os.path.join(h, ".codex", "skills", ".system", "skill-creator"))
        mkskill(os.path.join(h, ".codex", "skills", "hand-made"))
        mkskill(os.path.join(h, ".cursor", "skills", "named-differently"), "other-name")


class UT14_List(Base):
    def test_labels(self):
        self.assertEqual(self.run_cli("install", "--cli", "cursor,codex", "--url", URL + "sm-test-beta")[0], 0)
        if can_symlink(self.tmp):
            os.symlink(os.path.join(self.tmp, "elsewhere"), os.path.join(self.home, ".codex", "skills", "linked"))
        snap = self.snapshot(self.home)
        log_before = read_text(os.path.join(self.state_dir, "actions.log"))
        code, out, err = self.run_cli("list", "--format", "json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        lab = {(e["cli"], e.get("group", ""), e["name"]): e["label"] for e in d["entries"]}
        self.assertEqual(lab[("cursor", "", "sm-test-beta")], "recorded")
        self.assertEqual(lab[("codex", "", "sm-test-beta")], "recorded")
        self.assertEqual(lab[("codex", "", "hand-made")], "unrecorded")
        self.assertEqual(lab[("cursor", "", "create-skill")], "product-managed")
        self.assertEqual(lab[("claude", "org_acct", "docx")], "product-managed")
        self.assertEqual(lab[("claude", "org_acct", "pdf")], "product-managed")
        self.assertEqual(lab[("codex", "", "skill-creator")], "product-managed")
        self.assertNotIn(("claude", "", "old"), lab)
        if can_symlink(self.tmp):
            self.assertEqual(lab[("codex", "", "linked")], "link")
        e = [x for x in d["entries"] if x["name"] == "named-differently"][0]
        self.assertIn("differs", e["warning"])
        rec = [x for x in d["entries"] if x["name"] == "sm-test-beta"][0]
        self.assertEqual(rec["pinned_commit"], self.c1)
        self.assertEqual(self.snapshot(self.home), snap, "list is read-only")
        self.assertEqual(read_text(os.path.join(self.state_dir, "actions.log")), log_before)

    def test_cli_filter_and_table(self):
        code, out, err = self.run_cli("list", "--cli", "codex")
        self.assertEqual(code, 0, err)
        self.assertIn("hand-made", out)
        self.assertNotIn("create-skill", out)
        self.assertEqual(self.gh.calls, [], "list makes no GitHub calls")

    def test_absent_root_noted(self):
        res = INV.list_skills(("claude",), os.path.join(self.tmp, "nohome"))
        self.assertEqual(res["entries"], [])
        self.assertTrue(res["notes"])


class UT15_Check(Base):
    rec = {"repo_full_name": "o/r", "repo_id": 5, "folder_path": "skills/x", "folder_tree_oid": "t1",
           "pinned_commit": "c1" * 20}

    def v(self, oid="t1", head="c1" * 20, name="o/r", rid=5):
        return {"nameWithOwner": name, "databaseId": rid, "isArchived": False,
                "defaultBranchRef": {"target": {"oid": head, "tree": {"oid": "root"}}},
                "f": {"__typename": "Tree", "oid": oid} if oid else None}

    def test_pure_cases(self):
        e = INV.evaluate
        self.assertEqual(e(self.rec, self.v())["status"], "up-to-date")
        self.assertFalse(e(self.rec, self.v())["head_moved"])
        r = e(self.rec, self.v(head="c9" * 20))
        self.assertEqual((r["status"], r["head_moved"]), ("up-to-date", True))
        self.assertEqual(e(self.rec, self.v(oid="t2"))["status"], "update-available")
        self.assertEqual(e(self.rec, self.v(oid=None))["status"], "folder-gone-upstream")
        self.assertEqual(e(self.rec, self.v(name="new/r"))["renamed_to"], "new/r")
        self.assertEqual(e(self.rec, None)["status"], "repo-not-found")
        self.assertEqual(e(self.rec, self.v(rid=6))["status"], "repo-identity-changed")
        root = dict(self.rec, folder_path="", folder_tree_oid="root")
        self.assertEqual(e(root, self.v(oid=None))["status"], "up-to-date")

    def test_end_to_end_commits_2_and_3(self):
        self.assertEqual(self.run_cli("install", "--cli", "cursor,codex", "--url", URL + "sm-test-alpha")[0], 0)
        self.assertEqual(self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-beta")[0], 0)
        beta_rec_before, _ = R.read(os.path.join(self.home, ".cursor", "skills", "sm-test-beta"))
        f2 = dict(self.files)
        f2["skills/sm-test-alpha/SKILL.md"] = ("100644", self.files["skills/sm-test-alpha/SKILL.md"][1].replace(b"V1", b"V2"))
        self.repo.commit(f2, ref="main")
        f3 = dict(f2)
        f3["README.md"] = ("100644", b"commit 3\n")
        self.repo.commit(f3, ref="main")
        self.clock.advance(3600)
        code, out, err = self.run_cli("check", "--format", "json")
        self.assertEqual(code, 0, err)
        res = {(r["cli"], r["name"]): r for r in json.loads(out)["results"]}
        self.assertEqual(res[("cursor", "sm-test-alpha")]["status"], "update-available")
        self.assertEqual(res[("codex", "sm-test-alpha")]["status"], "update-available")
        self.assertEqual(res[("cursor", "sm-test-beta")]["status"], "up-to-date")
        self.assertTrue(res[("cursor", "sm-test-beta")]["head_moved"])
        self.assertEqual(res[("codex", "hand-made")]["status"], "no-record")
        self.assertEqual(res[("codex", "hand-made")]["message"], "no source record, cannot check")
        self.assertEqual(res[("claude", "docx")]["status"], "product-managed")
        beta_rec_after, _ = R.read(os.path.join(self.home, ".cursor", "skills", "sm-test-beta"))
        self.assertNotEqual(beta_rec_after["last_checked_at"], beta_rec_before["last_checked_at"])
        changed = {k for k in beta_rec_after if beta_rec_after.get(k) != beta_rec_before.get(k)}
        self.assertEqual(changed, {"last_checked_at", "last_check_result"})
        self.assertGreaterEqual(self.gh.count("graphql"), 1)
        self.assertFalse([c for c in self.gh.calls if c[2] == "search/code"])

    def test_replace_applies_upgrade_with_yes(self):
        self.assertEqual(self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-alpha")[0], 0)
        f2 = dict(self.files)
        f2["skills/sm-test-alpha/SKILL.md"] = ("100644", b"---\nname: sm-test-alpha\ndescription: v2\n---\n")
        c2 = self.repo.commit(f2, ref="main")
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-alpha", "--replace")
        self.assertEqual(code, 3, "replace without Raymond's yes is refused")
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-alpha", "--replace",
                                      "--yes-raymond", "Yes, replace alpha.", "--format", "json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertEqual(d["pinned_commit"], c2)
        self.assertTrue(os.path.isdir(d["installed"][0]["old_in_trash"]))
        code, out, err = self.run_cli("check", "--cli", "cursor", "--name", "sm-test-alpha", "--format", "json")
        self.assertEqual(json.loads(out)["results"][0]["status"], "up-to-date")

    def _log(self):
        return [json.loads(x) for x in read_text(os.path.join(self.state_dir, "actions.log")).splitlines()]

    def test_install_and_replace_log_pinned_commit_and_source_url(self):
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-alpha", "--format", "json")
        self.assertEqual(code, 0, err)
        d1 = json.loads(out)
        ins = [x for x in self._log() if x["action"] == "install"]
        self.assertEqual(len(ins), 1)
        det = ins[0]["detail"]
        self.assertEqual(det["pinned_commit"], d1["pinned_commit"])
        self.assertEqual(det["source_url"], d1["source_url"])
        self.assertEqual((det["cli"], det["skill"], det["folder_path"]), ("cursor", "sm-test-alpha", "skills/sm-test-alpha"))
        self.assertEqual(det["repo"], d1["repo"])
        self.assertIn("from", det)
        f2 = dict(self.files)
        f2["skills/sm-test-alpha/SKILL.md"] = ("100644", b"---\nname: sm-test-alpha\ndescription: v2\n---\n")
        c2 = self.repo.commit(f2, ref="main")
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-alpha", "--replace",
                                      "--yes-raymond", "Yes, replace alpha.", "--format", "json")
        self.assertEqual(code, 0, err)
        log = self._log()
        rep = [x for x in log if x["action"] == "replace-install"]
        self.assertEqual(len(rep), 1)
        self.assertEqual(rep[0]["detail"]["pinned_commit"], c2)
        self.assertEqual(rep[0]["detail"]["source_url"], json.loads(out)["source_url"])
        old = [x for x in log if x["action"] == "replace-move-old-to-trash"][0]
        # trash layout: <state>/trash/<timestamp>-<pid>/<cli>/<name>
        rel = os.path.relpath(old["path"], os.path.join(self.state_dir, "trash")).replace(os.sep, "/").split("/")
        self.assertEqual((len(rel), rel[1], rel[2]), (3, "cursor", "sm-test-alpha"))

    def test_replace_refuses_unrecorded(self):
        mkskill(os.path.join(self.home, ".cursor", "skills", "sm-test-gamma"))
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-gamma", "--replace",
                                      "--yes-raymond", "yes")
        self.assertEqual(code, 3)
        self.assertIn("no Skill Manager record", err)


class UT16_Uninstall(Base):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-beta")[0], 0)
        self.target = os.path.join(self.home, ".cursor", "skills", "sm-test-beta")

    def test_dry_run_default(self):
        code, out, err = self.run_cli("uninstall", "--cli", "cursor", "--name", "sm-test-beta", "--format", "json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertTrue(d["dry_run"])
        self.assertFalse(d["done"])
        self.assertEqual(d["path"], self.target)
        self.assertTrue(os.path.isdir(self.target))
        self.assertIn("needs Raymond's explicit yes", d["message"])

    def test_with_yes_moves_to_trash_and_logs(self):
        code, out, err = self.run_cli("uninstall", "--cli", "cursor", "--name", "sm-test-beta", "--yes-raymond",
                                      "Yes, remove sm-test-beta.", "--format", "json")
        self.assertEqual(code, 0, err)
        d = json.loads(out)
        self.assertFalse(os.path.exists(self.target))
        self.assertTrue(os.path.isfile(os.path.join(d["trash_path"], "SKILL.md")))
        self.assertTrue(d["trash_path"].startswith(os.path.join(self.state_dir, "trash")))
        log = [json.loads(x) for x in read_text(os.path.join(self.state_dir, "actions.log")).splitlines()]
        u = [x for x in log if x["action"] == "uninstall"][0]
        self.assertEqual(u["detail"]["raymond_yes"], "Yes, remove sm-test-beta.")
        # trash is never purged: a second uninstall keeps the first trash copy
        self.assertEqual(self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-beta")[0], 0)
        self.clock.advance(5)
        self.run_cli("uninstall", "--cli", "cursor", "--name", "sm-test-beta", "--yes-raymond", "yes again")
        self.assertTrue(os.path.isfile(os.path.join(d["trash_path"], "SKILL.md")))

    def test_unrecorded_needs_yes_too(self):
        code, out, err = self.run_cli("uninstall", "--cli", "codex", "--name", "hand-made")
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isdir(os.path.join(self.home, ".codex", "skills", "hand-made")))
        self.assertIn("Dry run", out)

    def test_refusals(self):
        cases = [("claude", "synced"), ("claude", ".trash"), ("codex", ".system"), ("cursor", "skills-cursor"),
                 ("cursor", "../skills-cursor/create-skill"), ("claude", "synced/org_acct/docx"), ("cursor", ".."),
                 ("cursor", "a\\b"), ("cursor", "CON")]
        snap = self.snapshot(self.home)
        for cli, name in cases:
            code, out, err = self.run_cli("uninstall", "--cli", cli, "--name", name, "--yes-raymond", "yes")
            self.assertEqual(code, 3, (cli, name, err))
        self.assertEqual(self.snapshot(self.home), snap)
        code, out, err = self.run_cli("uninstall", "--cli", "cursor", "--name", "not-there", "--yes-raymond", "yes")
        self.assertEqual(code, 4)
        code, out, err = self.run_cli("uninstall", "--cli", "cursor,codex", "--name", "sm-test-beta")
        self.assertEqual(code, 2, "exactly one CLI")

    def test_flag_required_for_real_removal(self):
        for quote in ("", " ", "y"):
            self.run_cli("uninstall", "--cli", "cursor", "--name", "sm-test-beta", "--yes-raymond", quote)
            self.assertTrue(os.path.isdir(self.target))

    @unittest.skipUnless(hasattr(os, "symlink"), "no symlinks")
    def test_links_refused(self):
        if not can_symlink(self.tmp):
            self.skipTest("cannot create symlinks here")
        outside = os.path.join(self.tmp, "outside-skill")
        mkskill(outside)
        os.symlink(outside, os.path.join(self.home, ".cursor", "skills", "linked"))
        code, out, err = self.run_cli("uninstall", "--cli", "cursor", "--name", "linked", "--yes-raymond", "yes")
        self.assertEqual(code, 3)
        self.assertTrue(os.path.isdir(outside))
        os.symlink(os.path.join(outside, "SKILL.md"), os.path.join(self.target, "inner-link"))
        code, out, err = self.run_cli("uninstall", "--cli", "cursor", "--name", "sm-test-beta", "--yes-raymond", "yes")
        self.assertEqual(code, 3)
        # a skill root that is itself a link is refused (outside-root protection)
        codex_skills = os.path.join(self.home, ".codex", "skills")
        os.rename(codex_skills, codex_skills + "-real")
        os.symlink(codex_skills + "-real", codex_skills)
        code, out, err = self.run_cli("uninstall", "--cli", "codex", "--name", "hand-made", "--yes-raymond", "yes")
        self.assertEqual(code, 3)
        self.assertTrue(os.path.isdir(os.path.join(codex_skills + "-real", "hand-made")))


if __name__ == "__main__":
    unittest.main()
