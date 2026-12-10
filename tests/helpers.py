import io
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from skillmgr import cli  # noqa: E402
from fakegh import Clock, FakeBackend, fixture, fixture_skills_repo  # noqa: E402,F401


class Sandbox(unittest.TestCase):
    """Temp home + temp state + fake GitHub + fake clock for every test."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sm-ut-")
        self.home = os.path.join(self.tmp, "home")
        self.state_dir = os.path.join(self.tmp, "state")
        os.makedirs(self.home)
        self.clock = Clock()
        self.gh = FakeBackend(self.clock)
        self.env = {"HOME": self.home, "USERPROFILE": self.home, "SKILL_MANAGER_STATE": self.state_dir}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_cli_dirs(self, *clis):
        for c in clis:
            os.makedirs(os.path.join(self.home, "." + c), exist_ok=True)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), backend=self.gh, clock=self.clock, sleep=self.clock.sleep, env=self.env,
                        stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    def install_catalog(self, extra_seed_repo=None, age_days=1.0):
        import json
        cat = fixture("catalog.json")
        cat["built_at_epoch"] = self.clock() - age_days * 86400
        if extra_seed_repo is not None:
            folders = sorted({p.rsplit("/", 1)[0] for p in extra_seed_repo.commits[extra_seed_repo.head()]["files"]
                              if p.endswith("/SKILL.md")})
            cat["seeds"].append({"full_name": extra_seed_repo.full_name, "stars": 0, "archived": extra_seed_repo.archived,
                                 "fork": False, "default_branch": "main", "etag": None, "tree_sha": None,
                                 "truncated": False, "folders": folders, "extra": True})
        os.makedirs(self.state_dir, exist_ok=True)
        with open(os.path.join(self.state_dir, "catalog.json"), "w", encoding="utf-8") as f:
            json.dump(cat, f)
        return cat

    def snapshot(self, top):
        snap = {}
        for dp, dns, fns in os.walk(top):
            for n in dns + fns:
                p = os.path.join(dp, n)
                st = os.lstat(p)
                snap[os.path.relpath(p, top)] = (st.st_mode, st.st_size, st.st_mtime_ns)
        return snap


def read_text(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()
