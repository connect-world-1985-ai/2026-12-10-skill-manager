#!/usr/bin/env python3
"""Skill Manager: search GitHub for agent skills and install, list, check and
uninstall them in the per-CLI folders of Cursor, Claude Code and Codex.

Run `python3 skill_manager.py --help`. Python standard library only; needs `gh`
(logged in) at runtime. See README.md and RUNBOOK.md.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from skillmgr.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
