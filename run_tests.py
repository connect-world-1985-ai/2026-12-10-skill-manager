#!/usr/bin/env python3
"""One offline command for the Skill Manager unit tests (plan 14.1, UT-01..UT-22).

    python3 run_tests.py [--log FILE]

All GitHub traffic is served from recorded fixtures by a fake gh backend.
SKILL_MANAGER_OFFLINE=1 makes any real gh/raw call fail, and HOME/USERPROFILE
point at a throwaway folder so no real skill folder can be touched.
"""
import argparse
import io
import os
import platform
import re
import shutil
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class Result(unittest.TextTestResult):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.outcomes = []

    def addSuccess(self, t):
        super().addSuccess(t); self.outcomes.append((t, "PASS"))

    def addFailure(self, t, e):
        super().addFailure(t, e); self.outcomes.append((t, "FAIL"))

    def addError(self, t, e):
        super().addError(t, e); self.outcomes.append((t, "ERROR"))

    def addSkip(self, t, r):
        super().addSkip(t, r); self.outcomes.append((t, "SKIP"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log")
    args = ap.parse_args()
    guard = tempfile.mkdtemp(prefix="sm-guard-")
    os.environ.update({"SKILL_MANAGER_OFFLINE": "1", "HOME": guard, "USERPROFILE": guard,
                       "SKILL_MANAGER_STATE": os.path.join(guard, ".skill-manager")})
    sys.path[:0] = [HERE, os.path.join(HERE, "tests")]
    import warnings
    warnings.simplefilter("error", ResourceWarning)
    buf = io.StringIO()
    suite = unittest.defaultTestLoader.discover(os.path.join(HERE, "tests"), top_level_dir=os.path.join(HERE, "tests"))
    t0 = time.time()
    runner = unittest.TextTestRunner(stream=buf, verbosity=2, resultclass=Result)
    res = runner.run(suite)
    per = {}
    for t, o in res.outcomes:
        m = re.search(r"UT(\d\d)", type(t).__name__)
        key = "UT-%s" % m.group(1) if m else "other"
        per.setdefault(key, []).append(o)
    lines = ["Skill Manager unit tests (offline, recorded fixtures)",
             "date: %s" % time.strftime("%Y-%m-%d %H:%M:%S %Z"),
             "python: %s on %s" % (platform.python_version(), platform.platform()),
             "command: python3 run_tests.py", "", buf.getvalue(), "Per-UT summary:"]
    for k in sorted(per):
        outs = per[k]
        status = "PASS" if all(o in ("PASS", "SKIP") for o in outs) else "FAIL"
        lines.append("  %-6s %s  (%d tests, %d skipped)" % (k, status, len(outs), outs.count("SKIP")))
    missing = ["UT-%02d" % i for i in range(1, 23) if "UT-%02d" % i not in per]
    lines.append("UT ids with no tests: %s" % (", ".join(missing) or "none"))
    lines.append("TOTAL: %d run, %d failures, %d errors, %d skipped, %.1fs"
                 % (res.testsRun, len(res.failures), len(res.errors), len(res.skipped), time.time() - t0))
    ok = res.wasSuccessful() and not missing
    lines.append("RESULT: %s" % ("ALL PASS" if ok else "FAILED"))
    text = "\n".join(lines) + "\n"
    sys.stdout.write(text)
    if args.log:
        os.makedirs(os.path.dirname(os.path.abspath(args.log)), exist_ok=True)
        with open(args.log, "w", encoding="utf-8") as f:
            f.write(text)
    shutil.rmtree(guard, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
