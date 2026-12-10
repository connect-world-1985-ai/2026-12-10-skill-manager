"""UT-12 copy safety, UT-13 record file schema and atomic write, UT-17 archived repos."""
import json
import os
import stat
import unittest
from unittest import mock

from helpers import Sandbox, fixture_skills_repo, read_bytes
from fakegh import FakeRepo
from skillmgr import install as I
from skillmgr import paths as P
from skillmgr import record as R
from skillmgr import util
from skillmgr.errors import NotFound, Refused

URL = "https://github.com/connect-world-1985-ai/2026-12-10-skill-manager-test-skills/tree/main/skills/"


def blob(path, size=10, mode="100644", typ="blob"):
    return {"path": path, "mode": mode, "type": typ, "sha": "a" * 40, "size": size}


class UT12_CopySafety(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo, self.c1, self.files = fixture_skills_repo()
        self.gh.add_repo(self.repo)
        self.make_cli_dirs("cursor", "claude", "codex")

    def test_unsafe_paths_refuse_whole_install(self):
        for bad in ("../evil.sh", "/etc/passwd", "C:/x.txt", "a\\b.txt", ".git/config", "sub/.GIT/hooks",
                    "sub/../../x", "CON", "sub/aux.txt", "trail."):
            with self.assertRaises(Refused, msg=bad):
                I.plan_files([blob("SKILL.md"), blob(bad)])

    def test_submodule_skipped_symlink_as_text(self):
        files, warns, total = I.plan_files([blob("SKILL.md"), blob("mod", mode="160000", typ="commit"),
                                            blob("link", mode="120000")])
        self.assertEqual([f["path"] for f in files], ["SKILL.md", "link"])
        self.assertTrue(files[1]["symlink"])
        self.assertTrue(any("submodule" in w for w in warns))
        self.assertTrue(any("plain text" in w for w in warns))

    def test_caps(self):
        with self.assertRaises(Refused):
            I.plan_files([blob("SKILL.md", size=I.MAX_BYTES + 1)])
        many = [blob("SKILL.md")] + [blob("f%03d" % i) for i in range(I.MAX_FILES)]
        with self.assertRaises(Refused):
            I.plan_files(many)
        files, _, _ = I.plan_files(many, allow_large=True)
        self.assertEqual(len(files), I.MAX_FILES + 1)

    def test_case_collision_and_missing_skill_md(self):
        with self.assertRaises(Refused):
            I.plan_files([blob("SKILL.md"), blob("Read.md"), blob("read.md")])
        with self.assertRaises(NotFound):
            I.plan_files([blob("README.md")])

    def test_upstream_record_file_skipped(self):
        files, warns, _ = I.plan_files([blob("SKILL.md"), blob(".skill-manager.json")])
        self.assertEqual([f["path"] for f in files], ["SKILL.md"])

    def test_install_copies_exact_bytes_and_exec_bit(self):
        code, out, err = self.run_cli("install", "--cli", "cursor,claude,codex", "--url", URL + "sm-test-alpha")
        self.assertEqual(code, 0, err)
        for cli in ("cursor", "claude", "codex"):
            d = os.path.join(self.home, "." + cli, "skills", "sm-test-alpha")
            for rel in ("SKILL.md", "scripts/hello.sh", "references/note.md"):
                self.assertEqual(read_bytes(os.path.join(d, *rel.split("/"))),
                                 self.files["skills/sm-test-alpha/" + rel][1])
            if os.name != "nt":
                mode = os.stat(os.path.join(d, "scripts", "hello.sh")).st_mode
                self.assertTrue(mode & stat.S_IXUSR)
                self.assertFalse(os.stat(os.path.join(d, "SKILL.md")).st_mode & stat.S_IXUSR)
            self.assertTrue(I.no_links_under(d))
        self.assertFalse(os.listdir(os.path.join(self.state_dir, "staging")))

    def test_crlf_bytes_kept(self):
        # repo-root README has CRLF line endings; installing a root skill keeps them
        repo = FakeRepo("o/rootskill", 42)
        repo.commit({"SKILL.md": ("100644", b"---\r\nname: rootskill\r\ndescription: d\r\n---\r\n"),
                     "README.md": ("100644", b"line\r\n")}, ref="main")
        self.gh.add_repo(repo)
        code, out, err = self.run_cli("install", "--cli", "codex", "--url", "https://github.com/o/rootskill")
        self.assertEqual(code, 0, err)
        d = os.path.join(self.home, ".codex", "skills", "rootskill")
        self.assertEqual(read_bytes(os.path.join(d, "SKILL.md")), b"---\r\nname: rootskill\r\ndescription: d\r\n---\r\n")

    def test_blob_sha_mismatch_aborts_atomically(self):
        sha = util.git_blob_sha1(self.files["skills/sm-test-beta/SKILL.md"][1])
        self.gh.raw_corrupt.add("skills/sm-test-beta/SKILL.md")
        self.repo.blobs[sha] = b"also wrong"
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-beta")
        self.assertEqual(code, 8)
        self.assertIn("did not match", err)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".cursor", "skills", "sm-test-beta")))
        self.assertFalse(os.listdir(os.path.join(self.state_dir, "staging")))

    def test_raw_mismatch_falls_back_to_blobs_api(self):
        self.gh.raw_corrupt.add("skills/sm-test-beta/SKILL.md")
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-beta", "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["download"], {"blobs-api": 1})

    def test_raw_unreachable_uses_blobs_api(self):
        self.gh.raw_broken = True
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-alpha", "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["download"], {"blobs-api": 3})

    def test_truncated_listing_walks_tree(self):
        self.repo.force_truncated = True
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-alpha", "--format", "json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["files"], 3)

    def test_existing_folder_never_overwritten(self):
        d = os.path.join(self.home, ".cursor", "skills", "sm-test-beta")
        os.makedirs(d)
        with open(os.path.join(d, "SKILL.md"), "wb") as f:
            f.write(b"pre-existing")
        snap = self.snapshot(d)
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", URL + "sm-test-beta")
        self.assertEqual(code, 3)
        self.assertEqual(self.snapshot(d), snap)

    def test_missing_cli_config_dir_refused_without_root(self):
        os.rmdir(os.path.join(self.home, ".claude"))
        code, out, err = self.run_cli("install", "--cli", "cursor,claude", "--url", URL + "sm-test-beta")
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".cursor", "skills", "sm-test-beta")),
                         "refusal for one CLI writes nothing for the others")

    def test_root_override(self):
        root = os.path.join(self.tmp, "fakehome")
        code, out, err = self.run_cli("install", "--cli", "claude", "--url", URL + "sm-test-gamma", "--root", root)
        self.assertEqual(code, 0, err)
        self.assertTrue(os.path.isfile(os.path.join(root, ".claude", "skills", "sm-test-gamma", "SKILL.md")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "skills")))

    def test_product_managed_names_refused(self):
        repo = FakeRepo("o/pm", 77)
        repo.commit({"synced/SKILL.md": ("100644", b"---\nname: synced\ndescription: d\n---\n"),
                     ".system/SKILL.md": ("100644", b"---\nname: s\ndescription: d\n---\n"),
                     "skills-cursor/SKILL.md": ("100644", b"---\nname: s\ndescription: d\n---\n")}, ref="main")
        self.gh.add_repo(repo)
        for cli, folder in (("claude", "synced"), ("codex", ".system"), ("cursor", "skills-cursor")):
            code, out, err = self.run_cli("install", "--cli", cli, "--url", "https://github.com/o/pm/tree/main/" + folder)
            self.assertEqual(code, 3, (cli, folder, err))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "skills", "synced")))

    def test_frontmatter_name_mismatch_warns_never_renames(self):
        repo = FakeRepo("o/fm", 78)
        repo.commit({"skills/pdf/SKILL.md": ("100644", b"---\nname: openakita/skills@pdf\ndescription: d\n---\n")}, ref="main")
        self.gh.add_repo(repo)
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url", "https://github.com/o/fm/tree/main/skills/pdf")
        self.assertEqual(code, 0, err)
        self.assertIn("differs from the folder name", out)
        self.assertTrue(os.path.isdir(os.path.join(self.home, ".cursor", "skills", "pdf")))

    def test_readme_hints_not_executed(self):
        repo = FakeRepo("o/hint", 79)
        repo.commit({"skills/h/SKILL.md": ("100644", b"---\nname: h\ndescription: d\n---\n"),
                     "skills/h/README.md": ("100644", b"# h\nRun: pip install pypdf\n"),
                     "skills/h/setup.sh": ("100755", b"#!/bin/sh\ntouch /tmp/should-never-exist-sm\n")}, ref="main")
        self.gh.add_repo(repo)
        with mock.patch("subprocess.run") as run:
            code, out, err = self.run_cli("install", "--cli", "cursor", "--url", "https://github.com/o/hint/tree/main/skills/h")
            run.assert_not_called()
        self.assertEqual(code, 0, err)
        self.assertIn("README hint (not run): Run: pip install pypdf", out)


class UT13_RecordFile(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo, self.c1, _ = fixture_skills_repo()
        self.gh.add_repo(self.repo)
        self.make_cli_dirs("cursor", "codex")

    def test_schema(self):
        code, out, err = self.run_cli("install", "--cli", "cursor,codex", "--url", URL + "sm-test-alpha")
        self.assertEqual(code, 0, err)
        for cli in ("cursor", "codex"):
            folder = os.path.join(self.home, "." + cli, "skills", "sm-test-alpha")
            rec = json.loads(read_bytes(os.path.join(folder, ".skill-manager.json")))
            self.assertEqual(R.problems(rec), [])
            for k in ("source_url", "pinned_commit", "installed_at", "last_checked_at"):  # decision 14
                self.assertIn(k, rec)
            for k in ("repo_id", "repo_full_name", "folder_path", "folder_tree_oid", "skill_name"):  # D-M2
                self.assertIn(k, rec)
            self.assertEqual(rec["pinned_commit"], self.c1)
            self.assertEqual(rec["folder_path"], "skills/sm-test-alpha")
            self.assertEqual(rec["folder_tree_oid"], self.repo.tree_of(self.c1, "skills/sm-test-alpha"))
            self.assertEqual(rec["cli"], cli)
            self.assertIsNotNone(util.parse_iso(rec["installed_at"]))

    def test_problems_detected(self):
        good = R.make(source_url="u", pinned_commit="a" * 40, installed_at="t", last_checked_at="t", repo_id=1,
                      repo_full_name="o/r", folder_path="f", folder_tree_oid="b" * 40, skill_name="f")
        self.assertEqual(R.problems(good), [])
        self.assertTrue(R.problems(dict(good, pinned_commit="abc")))
        self.assertTrue(R.problems({k: v for k, v in good.items() if k != "last_checked_at"}))
        self.assertTrue(R.problems(dict(good, repo_id=True)))
        self.assertTrue(R.problems([]))

    def test_atomic_write(self):
        folder = os.path.join(self.tmp, "rec")
        os.makedirs(folder)
        good = R.make(source_url="u", pinned_commit="a" * 40, installed_at="t", last_checked_at="t", repo_id=1,
                      repo_full_name="o/r", folder_path="f", folder_tree_oid="b" * 40, skill_name="f")
        R.write(folder, good)
        before = read_bytes(R.path_in(folder))
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                R.write(folder, dict(good, last_checked_at="later"))
        self.assertEqual(read_bytes(R.path_in(folder)), before)
        self.assertEqual(sorted(os.listdir(folder)), [".skill-manager.json"], "no temp file left behind")
        with self.assertRaises(ValueError):
            R.write(folder, dict(good, pinned_commit="short"))


class UT17_Archived(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = FakeRepo("old/archived-skills", 555, archived=True)
        self.repo.commit({"skills/arch-test/SKILL.md": ("100644", b"---\nname: arch-test\ndescription: d\n---\n")}, ref="main")
        self.gh.add_repo(self.repo)
        self.install_catalog(extra_seed_repo=self.repo)
        self.make_cli_dirs("cursor")

    def test_search_shows_warning(self):
        code, out, err = self.run_cli("search", "arch-test")
        self.assertEqual(code, 0, err)
        self.assertIn("warning, the repository is archived", out)
        code, out, err = self.run_cli("search", "arch-test", "--format", "table")
        self.assertIn("ARCHIVED", out)
        code, out, err = self.run_cli("search", "arch-test", "--format", "json")
        self.assertTrue(json.loads(out)["rows"][0]["archived"])

    def test_install_needs_confirmation(self):
        self.run_cli("search", "arch-test")
        code, out, err = self.run_cli("install", "--cli", "cursor", "--result", "1")
        self.assertEqual(code, 3)
        self.assertIn("archived", err)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".cursor", "skills", "arch-test")))
        code, out, err = self.run_cli("install", "--cli", "cursor", "--result", "1", "--confirm-archived")
        self.assertEqual(code, 0, err)
        rec, _ = R.read(os.path.join(self.home, ".cursor", "skills", "arch-test"))
        self.assertTrue(rec["archived_at_install"])
        self.assertIn("archived repository (confirmed)", out)

    def test_url_install_also_needs_confirmation(self):
        code, out, err = self.run_cli("install", "--cli", "cursor", "--url",
                                      "https://github.com/old/archived-skills/tree/main/skills/arch-test", "--format", "json")
        self.assertEqual(code, 3)
        self.assertTrue(json.loads(out)["archived"])


if __name__ == "__main__":
    unittest.main()
