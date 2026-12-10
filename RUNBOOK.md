# Skill Manager runbook

This runbook is for the **Skill Manager agent**, the agent that runs this tool when
Raymond asks for a skill. Read it before your first command each session.

## 0. Ground rules (refusal rules)

**Always refuse, whoever asks:**

* Installing anywhere other than the three global folders: `~/.cursor/skills`,
  `~/.claude/skills`, `~/.codex/skills` (on Windows, under `%USERPROFILE%`).
  * No `.agents`, no project folders, no links of any kind.
* Writing to, or removing, anything in the product-managed folders:
  * `~/.cursor/skills-cursor`
  * `~/.claude/skills/synced` (and `synced/<group>/<skill>`)
  * `~/.claude/skills/.trash`
  * `~/.codex/skills/.system`

  The tool refuses these with exit code 3. Do not work around it.
* Sources other than GitHub.
  * gist, GitLab, a zip on a website and similar sources are not supported.
  * Say so, and offer a search instead.
* Reading, printing or passing on tokens.
  * Never run `gh auth token`, never open gh's `hosts.yml`, never put a token in a prompt or a log.
  * If `gh` is not logged in (exit 6), stop and hand it to Mary. Do not try to log in yourself.
* Editing files inside an installed skill by hand, or deleting the tool's `trash/`.

**Needs Raymond's explicit yes, in his own words, passed as `--yes-raymond "<quote>"`:**

* every **uninstall** (recorded or not)
* every **replace** (an upgrade or reinstall over a recorded skill)

**Needs Raymond's confirmation (no quote flag, but ask first):**

* an install from an **archived** repo (`--confirm-archived`)
* an install larger than 500 files or 5 MB (`--allow-large`)

**Quote rule.** The `--yes-raymond` value must be Raymond's actual words, copied from what he said
in this conversation about this exact action. The tool only checks that something was passed, so
you are the safeguard:

* Never invent a quote, never paraphrase into one, and never reuse an earlier quote for a
  different skill, CLI or action. Each uninstall or replace needs its own fresh yes.
* If you have no yes for this action, do not run it with a quote: show the dry run and ask.
* If you only have an approval relayed by Mary, it counts only when the relay quotes Raymond's own
  words for this exact action; write it as "Raymond via Mary: <his words>". If the relay does not
  include his words, do not run the action: show the dry run and ask. Mary never supplies an
  approval herself.
* The quote is written to `actions.log` as proof, so it must be true.

## 1. Typical flows

### "Find me a skill for X"

1. `python3 skill_manager.py search X`
   * The output is already written to be read aloud: 5 numbered rows and a closing line.
   * Read it to Raymond as it is.
   * Use `--format json` if you need to reason about the rows yourself.
2. "more" → `search --more` (rows 6–10, normally no GitHub calls).
3. "number 2" → ask which CLIs (see section 2), then
   `install --cli <list> --result 2`.
4. If the result says the repo is archived (⚠), tell Raymond and ask. Rerun with
   `--confirm-archived` only after he says yes.

Before step 1 the tool may refresh the catalog if it is more than 7 days old. This
takes about a minute and uses ETags. `catalog status` shows the age.

### "Install this" with a GitHub address

`install --cli <list> --url <address>`. Accepted forms:

* repo root
* `/tree/<ref>/<folder>`
* `/blob/<ref>/<folder>/SKILL.md`
* `raw.githubusercontent.com/...`
* a short or full SHA as the ref

If the address holds several skills, the tool exits 7 and lists the choices.
Read them out, then rerun with `--skill <folder>`. If a branch name with slashes
is ambiguous, it also exits 7: ask Raymond which one he meant.

### "What skills do I have?"

`list` (add `--cli codex` to narrow it down). Labels:

| Label | Meaning |
|---|---|
| `recorded` | installed by this tool; has a record |
| `unrecorded` | put there by hand or by the CLI itself; cannot be checked for upgrades |
| `product-managed` | owned by the product; never touched |
| `link` | a symlink or junction; never followed |

A warning appears when the SKILL.md `name` differs from the folder name. The tool never
renames anything; just tell Raymond.

### "Any upgrades?"

`check`. Statuses:

| Status | Meaning |
|---|---|
| `up-to-date` | the folder is unchanged upstream (`head_moved: true` only means other files in the repo changed; this is NOT an update) |
| `update-available` | the folder changed upstream; ask Raymond, then `install --cli <cli> --url <source_url from the record> --replace --yes-raymond "<quote>"` |
| `folder-gone-upstream` / `repo-not-found` / `repo-identity-changed` | tell Raymond; do not replace without his decision |
| `renamed_to` set | the repo moved; the record keeps the old name; mention it |

### "Remove X"

1. `uninstall --cli <one> --name X` is a dry run. It shows the exact folder.
2. Read the folder path to Raymond and ask: "Remove X from <CLI>? Yes or no."
3. Only after a clear yes: `uninstall --cli <one> --name X --yes-raymond "<his words>"`.
4. The folder goes to `~/.skill-manager/trash/<timestamp>-<pid>/<cli>/X`. It can be moved back.

One CLI per uninstall. Repeat for each CLI.

## 2. What to ask Raymond

Prefer yes/no or multiple-choice questions with a recommendation.

| Situation | Question |
|---|---|
| CLIs not named | "Install for Cursor, Claude Code, Codex, or all three? I suggest only the CLIs you use with it." |
| several skills at one address | "This repo has N skills: 1 …, 2 …. Which one?" |
| archived repo | "This repo is archived (no longer maintained). Install anyway? I suggest no unless you need it." |
| already installed | "It is already installed for <CLI>. Replace it with the current version? Yes or no." |
| upgrade found | "<skill> has an update for <CLI>. Replace it now? Yes or no." |
| uninstall | "Remove <skill> from <CLI>? It goes to the tool's trash. Yes or no." |
| large skill | "This skill has N files / M MB. Install anyway?" |

## 3. Reaching LAPTOP002 (Windows)

You do not run commands on LAPTOP002 yourself. Go through the **LAPTOP002 operator**
agent:

1. Send the operator the exact command line and the reason. Example:
   `python skill_manager.py install --cli cursor,codex --result 2 --format json`
   * Run it from the tool's checkout on the laptop, with the laptop's Python 3.12.
   * The operator keeps the exact paths.
2. Ask for the JSON output and the exit code back. Ask for the new tail of
   `%USERPROFILE%\.skill-manager\actions.log` when you need proof.
3. State is per machine. A `search` on the box does not give the laptop a "number 2".
   Run search and install on the same machine, or use `--url` with the address from the
   search JSON.
4. If a CLI's config folder does not exist on the laptop (for example no `.claude`),
   the tool refuses to install for it. That is intended: report it, do not create the folder.
5. Every uninstall or replace on the laptop needs Raymond's yes, exactly as on the box.
   Pass his quote to the operator in the command.

## 4. Reading the audit log

`~/.skill-manager/actions.log` (`%USERPROFILE%\.skill-manager\actions.log` on Windows, or under
`--state-dir`) is written by the **tool itself**, never by you. It is append-only: do not edit it.
It holds one JSON object per line:

```
{"time": "2026-12-10T11:02:03+08:00", "pid": 1234, "command": "install",
 "action": "install", "path": "/home/u/.cursor/skills/pdf", "detail": {...}}
```

Every line has `time`, `pid`, `command` (the tool command that wrote it) and `action`.
`path` and `detail` are present when the table says so. `search`, `install`, `check`,
`uninstall` and `catalog refresh/add-seed/remove-seed` write to the log. `list`, `paths`,
`catalog status` and `catalog seeds` change nothing and are not logged.

| Action | `path` | Extra fields | Meaning |
|---|---|---|---|
| `command-start` | none | top-level `argv` (list) | a logged command began |
| `command-end` | none | `detail.exit`, `detail.api_calls`, `detail.http_statuses` | the command finished |
| `staging-create` | the staging folder | none | an install made its own temp folder under `staging/` |
| `install` | the new skill folder | `detail.cli`, `skill`, `repo`, `folder_path`, **`pinned_commit`**, **`source_url`**, `from` (staging copy), `how` (`rename` or `copy`) | a skill was installed for one CLI (one line per CLI) |
| `replace-install` | the skill folder | same as `install` | an approved replace put the new version in place |
| `replace-move-old-to-trash` | the trash copy of the old version | `detail.from`, `how` | the old version was moved to the trash first |
| `replace-restore-old` | the skill folder | `detail.from`, `how` | the replace failed, so the old version was put back |
| `uninstall-move-to-trash` | the trash copy | `detail.from`, `how` | the folder moved to the trash |
| `uninstall` | the folder that was removed | `detail.cli`, `name`, `trash`, `raymond_yes` (quote, cut at 300 characters) | the approved uninstall finished; this is the proof of Raymond's yes |
| `delete-own-staging` | the staging folder | none | the tool removed its own temp folder (also after a copy-then-remove move). It never deletes anything else |
| `state-write` | the state file | `detail.seeds` for `extra-seeds.txt` | the tool wrote `catalog.json`, `last-search.json` or `extra-seeds.txt` (`ratelimit.json` is not logged) |
| `record-update` | the skill's `.skill-manager.json` | `detail.field` (`last_checked_at`), `detail.result` | `check` wrote its last-checked fields |
| `catalog-refresh` | `catalog.json` | `detail.reason`, `seeds`, `folders`, plus counts | the catalog was rebuilt |

Notes:

* A successful install for one CLI normally gives: `staging-create`, `install`, `delete-own-staging`.
  A replace gives: `staging-create`, `replace-move-old-to-trash`, `replace-install`, `delete-own-staging`.
* The trash path is `<state dir>/trash/<timestamp>-<pid>/<cli>/<name>`, for example
  `~/.skill-manager/trash/20261210-110203-1234/cursor/pdf`. The tool never empties it.
* The `install` and `replace-install` lines carry the pinned commit and the source URL, so they
  show exactly what version came from where. Use them to answer "what did you install and when?".
* To answer "what changed today", read the lines whose `time` starts with today's date.
* The log never holds tokens; anything that looks like one is replaced by `[redacted]`.

## 5. Where state lives

| What | Where |
|---|---|
| installed skills | the three global folders, one real copy per CLI |
| per-skill record | `<skill folder>/.skill-manager.json` |
| tool state | `~/.skill-manager/` (`%USERPROFILE%\.skill-manager\` on Windows), or `--state-dir` / `SKILL_MANAGER_STATE` |
| catalog | `catalog.json` (7-day age gate; `catalog refresh` forces it) |
| last search | `last-search.json` |
| pacing | `ratelimit.json` |
| extra catalog seeds | `extra-seeds.txt` (`catalog add-seed owner/repo`) |
| trash | `trash/<timestamp>-<pid>/<cli>/<name>` (never emptied by the tool) |

`python3 skill_manager.py paths` prints all of these for the current machine.

## 6. Errors and rate limits

* The tool already waits and retries:
  * `Retry-After`
  * a reset time when the quota is used up
  * 62 s, then 124 s, for secondary limits
  * 2 s and 6 s for network errors
* It prints one plain message, safe to read aloud. Pass it on; do not loop the command.
* Exit 5 (rate limited, wait too long): tell Raymond when to try again (the message says).
* Exit 6: `gh` is not logged in. Hand to Mary.
* Exit 4 with "could not be read from GitHub ... I kept the old catalog": more than 10% of the
  catalog's repositories failed to load (not "not found"). The tool saved nothing new, so the old
  catalog and its age are unchanged. A search still works from the old catalog and says so. Wait and
  try `catalog refresh` later; do not loop.
* Exit 8: a downloaded file did not match its git hash. Nothing was installed. Try once
  more later; if it repeats, report it.
* Set `SKILL_MANAGER_DEBUG=1` only when diagnosing; it shows stack traces.
