# skill-manager

A small command-line tool that finds agent skills on GitHub and installs them as
real folder copies for three coding CLIs: Cursor, Claude Code and Codex.

* Python 3.12+ standard library only. At run time it needs `gh` (logged in) and nothing else.
* GitHub is the only source. All traffic goes through `gh api` (REST and GraphQL) and
  plain GETs from `raw.githubusercontent.com`. The tool never reads credentials.
* Each CLI gets its own copy in its own global folder:

  | CLI         | Linux / macOS        | Windows                          |
  |-------------|----------------------|----------------------------------|
  | Cursor      | `~/.cursor/skills`   | `%USERPROFILE%\.cursor\skills`   |
  | Claude Code | `~/.claude/skills`   | `%USERPROFILE%\.claude\skills`   |
  | Codex       | `~/.codex/skills`    | `%USERPROFILE%\.codex\skills`    |

  No `.agents` folder, no symlinks, no junctions, no hard links.
* The tool never writes inside product-managed folders: `~/.cursor/skills-cursor`,
  `~/.claude/skills/synced`, `~/.claude/skills/.trash` and `~/.codex/skills/.system`.

## Commands

```
python3 skill_manager.py search <query> [--more] [--deeper] [--batch] [--format spoken|table|json]
python3 skill_manager.py install --cli cursor,claude,codex (--url <GitHub URL> | --result <n>)
                                 [--skill <folder>] [--confirm-archived]
                                 [--replace --yes-raymond "<quote>"] [--allow-large] [--format text|json]
python3 skill_manager.py list [--cli ...] [--format table|json]
python3 skill_manager.py check [--cli ...] [--name <skill>] [--format table|json]
python3 skill_manager.py uninstall --cli <one> --name <skill> [--yes-raymond "<quote>"]   # dry run by default
python3 skill_manager.py catalog refresh|status|seeds|add-seed <owner/repo>|remove-seed <owner/repo>
python3 skill_manager.py paths
python3 skill_manager.py --version
```

Every command accepts `--state-dir` (default `~/.skill-manager`, or the
`SKILL_MANAGER_STATE` environment variable). `--root` is for tests only.

### Search

Two lanes are merged:

1. **Catalog**: about 60 seed repos found by GitHub topic search, plus their skill folders.
   It is refreshed on demand only when it is more than 7 days old, using ETags.
2. **Code search**: `filename:SKILL.md` searches on the query slug, up to 3 calls,
   spaced at least 7 seconds apart (12 seconds with `--batch`) and never more than 9 in a minute.

Exact folder-name matches always come before related ones. Each repo appears once,
with "+N more" when it has more matches. Identical copies are folded together. Rows are
sorted by stars, then forks. A search always shows 5 rows; `--more` shows the next 5
without new code searches. Archived repos are flagged and installing from one
needs `--confirm-archived`.

### Install

The tool resolves the source and pins a commit:

* A search result pins the default-branch HEAD at the moment it is selected.
* A URL that names a branch, tag or commit pins the commit that ref points to.
* A repo-root URL pins default-branch HEAD at that moment.

It then lists the folder at that commit and downloads every file. Each file is
checked against its git blob SHA-1, written to a staging folder, and moved into
place. Bytes are copied exactly, with no newline conversion, and the exec bit is kept.

Each installed folder gets a `.skill-manager.json` record:

* source URL
* pinned commit
* install time
* last-checked time
* repo id
* folder path
* folder tree oid
* skill name

An existing folder is never overwritten. `--replace` swaps a recorded skill for a new pin.
It needs `--yes-raymond`, and the old copy goes to the tool's trash.

### List, check, uninstall

* `list` scans the folders live and labels each entry `recorded`, `unrecorded`,
  `product-managed` or `link`. It is read-only and makes no network calls.
* `check` compares the recorded folder tree oid with the default-branch HEAD. A moved HEAD
  alone is never reported as an update. It writes only `last_checked_at` and `last_check_result`.
* `uninstall` is a dry run unless `--yes-raymond "<quote>"` is given. It moves the folder
  to `~/.skill-manager/trash/<timestamp>-<pid>/<cli>/<name>` and never deletes it.

### State and audit log

`~/.skill-manager/` holds the following:

| File | What it holds |
|---|---|
| `catalog.json` | the catalog |
| `last-search.json` | the last search, so "number 2" and "more" work later |
| `ratelimit.json` | pacing state |
| `extra-seeds.txt` | extra catalog seeds |
| `actions.log` | the audit log, one JSON object per line, written by the tool (install lines carry the pinned commit and source URL; see RUNBOOK §4) |
| `staging/` | temporary download folder |
| `trash/` | removed and replaced folders, as `trash/<timestamp>-<pid>/<cli>/<name>` |

### Exit codes

| Code | Meaning |
|---|---|
| 0 | ok |
| 1 | internal error |
| 2 | usage |
| 3 | refused by a safety rule |
| 4 | GitHub / not found / network |
| 5 | rate limited |
| 6 | gh not logged in |
| 7 | a choice is needed (e.g. which skill folder) |
| 8 | integrity check failed |

## Tests

```
python3 run_tests.py [--log results.txt]
```

Unit tests UT-01 to UT-22 run fully offline against fixtures recorded from real GitHub
responses (`tests/fixtures/`) and a fake `gh` backend. `SKILL_MANAGER_OFFLINE=1` is set,
so any real call fails, and HOME/USERPROFILE point at a throwaway folder. Windows path
rules are tested on any OS.

See `RUNBOOK.md` for how the operating agent uses the tool.
