"""UT-18 path map on Linux and Windows, no .agents, no link creation;
UT-22 Windows path safety (reserved names, drive letters, trailing dots, backslashes)."""
import ast
import os
import unittest
from unittest import mock

from helpers import ROOT, Sandbox, fixture_skills_repo, read_text
from skillmgr import install as I
from skillmgr import paths as P
from skillmgr.errors import Refused

WIN_HOME = r"C:\Users\tester"


def sources():
    pkg = os.path.join(ROOT, "skillmgr")
    return [os.path.join(ROOT, "skill_manager.py")] + [os.path.join(pkg, f) for f in sorted(os.listdir(pkg))
                                                         if f.endswith(".py")]


class UT18_PathMap(Sandbox):
    def test_linux_map(self):
        home = P.home_dir("linux", {"HOME": "/home/tester"})
        self.assertEqual(P.path_map(home, "linux"), {"cursor": "/home/tester/.cursor/skills",
                                                     "claude": "/home/tester/.claude/skills",
                                                     "codex": "/home/tester/.codex/skills"})
        self.assertEqual(P.default_state_dir(home, "linux"), "/home/tester/.skill-manager")

    def test_windows_map_under_fake_userprofile(self):
        home = P.home_dir("win32", {"USERPROFILE": WIN_HOME, "HOME": "/ignored"})
        self.assertEqual(home, WIN_HOME)
        self.assertEqual(P.path_map(home, "win32"), {"cursor": WIN_HOME + r"\.cursor\skills",
                                                     "claude": WIN_HOME + r"\.claude\skills",
                                                     "codex": WIN_HOME + r"\.codex\skills"})
        self.assertEqual(P.default_state_dir(home, "win32"), WIN_HOME + r"\.skill-manager")
        self.assertEqual(P.home_dir("win32", {"HOMEDRIVE": "D:", "HOMEPATH": r"\Users\t2"}), r"D:\Users\t2")
        pm = [str(p) for p in P.product_managed_paths("claude", home, "win32")]
        self.assertEqual(pm, [WIN_HOME + r"\.claude\skills\.trash", WIN_HOME + r"\.claude\skills\synced"])
        self.assertEqual([str(p) for p in P.product_managed_paths("cursor", home, "win32")],
                         [WIN_HOME + r"\.cursor\skills-cursor"])
        self.assertEqual([str(p) for p in P.product_managed_paths("codex", home, "win32")],
                         [WIN_HOME + r"\.codex\skills\.system"])

    def test_no_agents_anywhere(self):
        for plat, env in (("linux", {"HOME": "/home/t"}), ("win32", {"USERPROFILE": WIN_HOME})):
            for p in P.path_map(P.home_dir(plat, env), plat).values():
                self.assertNotIn(".agents", p)
        for f in sources():
            tree = ast.parse(read_text(f))
            docstrings = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body and \
                        isinstance(node.body[0], ast.Expr) and isinstance(getattr(node.body[0], "value", None), ast.Constant):
                    docstrings.add(id(node.body[0].value))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                    self.assertNotIn(".agents", node.value, f)

    def test_static_no_link_creation(self):
        banned = ["os.symlink", "symlink_to", "os.link(", "hardlink_to", "mklink", "CreateSymbolicLink",
                  "CreateJunction", "ln -s", "CreateHardLink"]
        for f in sources():
            text = read_text(f)
            for b in banned:
                self.assertNotIn(b, text, "%s contains %s" % (f, b))

    def test_runtime_no_link_creation(self):
        repo, c1, files = fixture_skills_repo()
        self.gh.add_repo(repo)
        self.make_cli_dirs("cursor", "claude", "codex")
        boom = mock.Mock(side_effect=AssertionError("link creation attempted"))
        with mock.patch("os.symlink", boom), mock.patch("os.link", boom):
            code, out, err = self.run_cli("install", "--cli", "cursor,claude,codex", "--url",
                                          "https://github.com/%s/tree/main/skills/sm-test-alpha" % repo.full_name)
        self.assertEqual(code, 0, err)
        boom.assert_not_called()
        for dp, dns, fns in os.walk(self.home):
            for n in dns + fns:
                self.assertFalse(os.path.islink(os.path.join(dp, n)))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".agents")))
        # each CLI has its own real copy (different inodes)
        inodes = {os.stat(os.path.join(self.home, "." + c, "skills", "sm-test-alpha", "SKILL.md")).st_ino
                  for c in ("cursor", "claude", "codex")}
        self.assertEqual(len(inodes), 3)

    def test_cli_list_parsing(self):
        self.assertEqual(P.parse_cli_list("codex,cursor"), ("codex", "cursor"))
        self.assertEqual(P.parse_cli_list("Claude-Code cursor cursor"), ("claude", "cursor"))
        self.assertEqual(P.parse_cli_list("all"), P.CLIS)
        for bad in ("agents", "", "vscode"):
            with self.assertRaises(Exception):
                P.parse_cli_list(bad)


class UT22_WindowsPathSafety(unittest.TestCase):
    def test_reserved_names(self):
        for n in ("CON", "con", "Con.txt", "PRN", "AUX", "aux.md", "NUL", "nul.tar.gz", "COM1", "com9.log", "LPT1",
                  "lpt9", "COM\u00b9", "CONIN$", "CON .txt"):
            self.assertIsNotNone(P.component_problem(n), n)
        for n in ("console", "CONx", "COM10", "LPT", "auxiliary.md", "nul_file"):
            self.assertIsNone(P.component_problem(n), n)

    def test_bad_characters_and_endings(self):
        for n in ("a:b", "a*b", 'a"b', "a|b", "a?b", "a<b", "a>b", "a\\b", "a/b", "name.", "name ", " lead",
                  "tab\tname", "", ".", ".."):
            self.assertIsNotNone(P.component_problem(n), repr(n))
        self.assertIsNone(P.component_problem(".hidden-file"))
        self.assertIsNone(P.component_problem("v1.2.3"))

    def test_rel_paths(self):
        for p in ("C:/x", "c:x", "C:\\x", "\\\\server\\share\\x", "//server/share", "a\\b", "/abs", "../x",
                  "a/../b", ".git/config", "a/.Git/x", "a//b", "a/./b", "scripts/run.", "d/CON/x"):
            self.assertIsNotNone(P.rel_path_problem(p), p)
        for p in ("SKILL.md", "scripts/hello.sh", "references/note.md", ".github/x.yml", "a.b/c-d_e"):
            self.assertIsNone(P.rel_path_problem(p), p)

    def test_join_safe_windows_flavour(self):
        out = P.join_safe(WIN_HOME + r"\.codex\skills\pdf", "scripts/run.py", "win32")
        self.assertEqual(str(out), WIN_HOME + r"\.codex\skills\pdf\scripts\run.py")
        with self.assertRaises(Refused):
            P.join_safe(WIN_HOME, "a\\..\\..\\x", "win32")
        with self.assertRaises(Refused):
            P.join_safe(WIN_HOME, "/".join(["d" * 50] * 6), "win32")  # longer than MAX_PATH
        self.assertEqual(str(P.join_safe("/home/t", "/".join(["d" * 50] * 6), "linux")).count("/"), 8)

    def test_skill_names(self):
        for n in ("CON", ".hidden", "synced", ".system", "skills-cursor", ".trash", "a.", ".skill-manager.json"):
            self.assertIsNotNone(P.skill_name_problem(n), n)
        self.assertIsNone(P.skill_name_problem("pdf"))
        self.assertIsNone(P.skill_name_problem("sm-test-alpha"))

    def test_case_collisions(self):
        self.assertEqual(P.case_collisions(["a/README.md", "a/readme.md", "b"]), [("a/README.md", "a/readme.md")])
        self.assertEqual(P.case_collisions(["a", "b"]), [])

    def test_installer_applies_windows_rules_everywhere(self):
        with self.assertRaises(Refused):
            I.plan_files([{"path": "SKILL.md", "type": "blob", "mode": "100644", "sha": "a" * 40, "size": 1},
                          {"path": "docs/nul.txt", "type": "blob", "mode": "100644", "sha": "b" * 40, "size": 1}])


if __name__ == "__main__":
    unittest.main()
