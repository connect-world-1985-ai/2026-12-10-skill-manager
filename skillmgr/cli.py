"""Command line interface. Exit codes:
0 ok · 1 internal error · 2 usage · 3 refused (nothing changed) · 4 GitHub error
5 rate-limited · 6 GitHub login missing/expired (hand back to Mary) · 7 needs a choice · 8 checksum mismatch
"""
import argparse
import os
import sys
import time

from . import VERSION
from . import catalog as C
from . import install as I
from . import inventory as INV
from . import output as O
from . import paths as P
from . import search as S
from . import uninstall as U
from . import util
from .errors import SkillManagerError, UsageError
from .github import Client
from .state import State


class Context:
    def __init__(self, state, client, home, clock=time.time, err=None):
        self.state, self.client, self.home, self.clock = state, client, home, clock
        self.err = err or sys.stderr


def _say(ctx, text):
    print(text, file=ctx.err, flush=True)


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--state-dir", help="state folder (default ~/.skill-manager; env SKILL_MANAGER_STATE)")
    p = argparse.ArgumentParser(prog="skill_manager.py", description="Search, install, list, check and uninstall "
                                "agent skills for Cursor, Claude Code and Codex (GitHub only).")
    p.add_argument("--version", action="version", version="skill-manager %s" % VERSION)
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("search", parents=[common], help="search GitHub for skills (5 results)")
    s.add_argument("query", nargs="*", help="what to search for, e.g. pdf or 'git commit'")
    s.add_argument("--more", action="store_true", help="next 5 results of the last search (no new code searches)")
    s.add_argument("--deeper", action="store_true", help="2 more code-search pages")
    s.add_argument("--batch", action="store_true", help="batch work: 12 s between code searches")
    s.add_argument("--format", choices=["spoken", "table", "json"], default="spoken")

    i = sub.add_parser("install", parents=[common], help="install a skill at a pinned commit")
    i.add_argument("--cli", required=True, help="one or more of cursor,claude,codex (comma separated)")
    g = i.add_mutually_exclusive_group(required=True)
    g.add_argument("--url", help="GitHub address of a repo, folder or SKILL.md")
    g.add_argument("--result", type=int, help="number from the last search")
    i.add_argument("--skill", help="which skill folder, when the address holds several")
    i.add_argument("--confirm-archived", action="store_true", help="install from an archived repo (after Raymond confirms)")
    i.add_argument("--replace", action="store_true", help="replace a recorded skill with the new pin (needs --yes-raymond)")
    i.add_argument("--yes-raymond", help="Raymond's explicit yes, in his words")
    i.add_argument("--allow-large", action="store_true", help="allow more than 500 files or 5 MB (ask Raymond first)")
    i.add_argument("--root", help="TESTS ONLY: use this folder as the home folder")
    i.add_argument("--format", choices=["text", "json"], default="text")

    l = sub.add_parser("list", parents=[common], help="list installed skills (live scan, read-only)")
    l.add_argument("--cli", default="cursor,claude,codex")
    l.add_argument("--root", help="TESTS ONLY: use this folder as the home folder")
    l.add_argument("--format", choices=["table", "json"], default="table")

    c = sub.add_parser("check", parents=[common], help="check recorded skills for upgrades")
    c.add_argument("--cli", default="cursor,claude,codex")
    c.add_argument("--name", help="only this skill")
    c.add_argument("--root", help="TESTS ONLY: use this folder as the home folder")
    c.add_argument("--format", choices=["table", "json"], default="table")

    u = sub.add_parser("uninstall", parents=[common], help="remove a skill (dry run unless --yes-raymond)")
    u.add_argument("--cli", required=True, help="exactly one of cursor, claude, codex")
    u.add_argument("--name", required=True)
    u.add_argument("--yes-raymond", help="Raymond's explicit yes, in his words")
    u.add_argument("--root", help="TESTS ONLY: use this folder as the home folder")
    u.add_argument("--format", choices=["text", "json"], default="text")

    k = sub.add_parser("catalog", parents=[common], help="catalog refresh | status | seeds | add-seed | remove-seed")
    k.add_argument("action", choices=["refresh", "status", "seeds", "add-seed", "remove-seed"])
    k.add_argument("repo", nargs="?", help="owner/repo for add-seed / remove-seed")
    k.add_argument("--format", choices=["text", "json"], default="text")

    sub.add_parser("paths", parents=[common], help="show the folders this tool uses")
    return p


def make_context(args, backend=None, clock=time.time, sleep=time.sleep, env=None, err=None):
    env = os.environ if env is None else env
    home = P.home_dir(env=env)
    state_dir = getattr(args, "state_dir", None) or env.get("SKILL_MANAGER_STATE") or P.default_state_dir(home)
    state = State(state_dir, clock)
    errs = err or sys.stderr
    client = Client(backend, state, clock, sleep, notify=lambda t: print(t, file=errs, flush=True))
    return Context(state, client, home, clock, errs)


def _api_counts(ctx):
    return dict(sorted(ctx.client.counts.items()))


def cmd_search(ctx, args, out):
    now = ctx.clock()
    if args.more:
        last = S.load_last(ctx.state)
        if not last:
            raise UsageError("There is no earlier search to continue. Say what to search for.")
        rows, meta = last["rows"], last["meta"]
        start = int(last.get("shown_upto", 0))
        if any(not r.get("enriched") for r in rows[start:start + S.PAGE_SIZE]):
            S.enrich_block(ctx.client, rows, start, S.PAGE_SIZE * 4)
        page_rows = rows[start:start + S.PAGE_SIZE]
        S.save_last(ctx.state, last["query"], last["slug"], rows, meta, start + len(page_rows), last["searched_at"])
    else:
        q = " ".join(args.query).strip()
        if not q:
            raise UsageError("Say what to search for, or use --more.")
        S.slugify(q)
        batch = ctx.client.limiter.note_query() or args.batch
        ctx.client.limiter.batch = batch
        cat, cinfo = S.catalog_for_search(ctx.client, ctx.state, now, notify=lambda t: _say(ctx, t))
        if cinfo.get("stale_used"):
            _say(ctx, "I could not refresh the skill catalog just now, so I used the older one.")
        rows, meta = S.run_search(q, ctx.client, cat, args.deeper)
        meta.update(catalog=cinfo, batch=batch)
        start = 0
        page_rows = rows[:S.PAGE_SIZE]
        S.save_last(ctx.state, q, meta["slug"], rows, meta, len(page_rows), util.now_iso(ctx.clock))
    total = len(rows)
    if args.format == "json":
        out.append(O.dumps(O.search_json(page_rows, start, meta, total, _api_counts(ctx))))
    elif args.format == "table":
        if page_rows:
            out.append(O.table(page_rows, start))
        out.append(O.spoken(page_rows, start, meta, total).splitlines()[-1] if page_rows else
                   O.spoken(page_rows, start, meta, total))
    else:
        out.append(O.spoken(page_rows, start, meta, total))
    return 0


def cmd_install(ctx, args, out):
    clis = P.parse_cli_list(args.cli)
    res = I.install(ctx, clis, url=args.url, result=args.result, skill=args.skill,
                    confirm_archived=args.confirm_archived, replace=args.replace, yes_raymond=args.yes_raymond,
                    test_root=os.path.abspath(args.root) if args.root else None, allow_large=args.allow_large)
    res["api_calls"] = _api_counts(ctx)
    if args.format == "json":
        out.append(O.dumps(res))
        return 0
    verb = "Replaced" if args.replace else "Installed"
    out.append("%s %s from %s at commit %s (%s) for %s." % (
        verb, res["skill"], res["repo"], res["pinned_commit"][:12], res["ref_kind"],
        ", ".join(P.CLI_LABEL[x["cli"]] for x in res["installed"])))
    for x in res["installed"]:
        out.append("  %s: %s" % (P.CLI_LABEL[x["cli"]], x["path"]) +
                   ("  (old copy in trash: %s)" % x["old_in_trash"] if x.get("old_in_trash") else ""))
    out.append("  %d files, %d bytes, every file checked against its git checksum." % (res["files"], res["bytes"]))
    for w in res["warnings"]:
        out.append("  Warning: %s" % w)
    for h in res["readme_hints"]:
        out.append("  README hint (not run): %s" % h)
    return 0


def _home_for(ctx, args):
    return os.path.abspath(args.root) if getattr(args, "root", None) else ctx.home


def cmd_list(ctx, args, out):
    res = INV.list_skills(P.parse_cli_list(args.cli), _home_for(ctx, args))
    if args.format == "json":
        out.append(O.dumps(res))
        return 0
    rows = [["CLI", "Skill", "Label", "Source", "Pinned", "Installed", "Last checked"]]
    for e in res["entries"]:
        rows.append([P.CLI_LABEL[e["cli"]], (e.get("group") + "/" if e.get("group") else "") + e["name"], e["label"],
                     e.get("repo", "") + ((" :: " + e["folder_path"]) if e.get("folder_path") else ""),
                     (e.get("pinned_commit") or "")[:12], (e.get("installed_at") or "")[:16],
                     (e.get("last_checked_at") or "")[:16]])
    out.append(O.render_table(rows) if len(rows) > 1 else "No skills found.")
    for n in res["notes"]:
        out.append("Note: %s" % n)
    return 0


def cmd_check(ctx, args, out):
    res = INV.check(ctx, P.parse_cli_list(args.cli), _home_for(ctx, args), args.name)
    res["api_calls"] = _api_counts(ctx)
    if args.format == "json":
        out.append(O.dumps(res))
        return 0
    rows = [["CLI", "Skill", "Status", "Details"]]
    for r in res["results"]:
        rows.append([P.CLI_LABEL[r["cli"]], r["name"], r["status"], r["message"] +
                     (" (renamed to %s)" % r["renamed_to"] if r.get("renamed_to") else "")])
    out.append(O.render_table(rows) if len(rows) > 1 else "Nothing to check.")
    return 0


def cmd_uninstall(ctx, args, out):
    cli = P.parse_cli_list(args.cli, allow_many=False)[0]
    res = U.uninstall(ctx, cli, args.name, _home_for(ctx, args), args.yes_raymond)
    out.append(O.dumps(res) if args.format == "json" else res["message"])
    return 0


def cmd_catalog(ctx, args, out):
    now = ctx.clock()
    if args.action == "refresh":
        cat = C.refresh(ctx.client, ctx.state, now, reason="catalog refresh command",
                        progress=None)
        st = C.status(cat, now)
        st["api_calls"] = _api_counts(ctx)
        st["stats"] = cat["stats"]
        st["notes"] = cat["notes"]
    elif args.action == "status":
        st = C.status(C.load(ctx.state), now)
    else:
        seeds = ctx.state.extra_seeds()
        if args.action in ("add-seed", "remove-seed"):
            if not args.repo or args.repo.count("/") != 1:
                raise UsageError("Give the repository as owner/repo.")
            if args.action == "add-seed" and args.repo.lower() not in [s.lower() for s in seeds]:
                seeds.append(args.repo)
            if args.action == "remove-seed":
                seeds = [s for s in seeds if s.lower() != args.repo.lower()]
            ctx.state.write_extra_seeds(seeds)
        st = {"extra_seeds": seeds,
              "note": "extra seeds are used from the next catalog refresh (run: catalog refresh)"}
    if args.format == "json":
        out.append(O.dumps(st))
    else:
        for k, v in st.items():
            out.append("%s: %s" % (k, v))
    return 0


def cmd_paths(ctx, args, out):
    out.append("home: %s" % ctx.home)
    for cli, p in P.path_map(ctx.home).items():
        out.append("%s skills: %s" % (P.CLI_LABEL[cli], p))
        for pm in P.product_managed_paths(cli, ctx.home):
            out.append("  product-managed (never written): %s" % pm)
    out.append("state: %s" % ctx.state.path)
    return 0


COMMANDS = {"search": cmd_search, "install": cmd_install, "list": cmd_list, "check": cmd_check,
            "uninstall": cmd_uninstall, "catalog": cmd_catalog, "paths": cmd_paths}
LOGGED = {"search", "install", "check", "uninstall", "catalog"}


def main(argv, backend=None, clock=time.time, sleep=time.sleep, env=None, stdout=None, stderr=None):
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code or 0)
    if not args.command:
        parser.print_help(stdout)
        return 2
    fmt = getattr(args, "format", "text")
    try:
        ctx = make_context(args, backend, clock, sleep, env, stderr)
    except SkillManagerError as e:
        print(e.message, file=stderr)
        return e.exit_code
    out = []
    logged = args.command in LOGGED and not (args.command == "catalog" and args.action in ("status", "seeds"))
    if logged:
        ctx.state.begin(args.command, argv)
        ctx.state.log("command-start")
    code = 0
    try:
        code = COMMANDS[args.command](ctx, args, out)
    except SkillManagerError as e:
        code = e.exit_code
        if fmt == "json":
            err = {"schema": "skill-manager/error/1", "error": e.message, "kind": e.kind, "exit_code": e.exit_code}
            err.update(e.details or {})
            out.append(O.dumps(err))
        else:
            print(e.message, file=stderr)
    except KeyboardInterrupt:
        code = 130
        print("Stopped.", file=stderr)
    except Exception as e:  # never show a stack trace to a voice user
        code = 1
        print("Internal error: %s: %s" % (type(e).__name__, util.redact(str(e))[:300]), file=stderr)
        if os.environ.get("SKILL_MANAGER_DEBUG") == "1":
            raise
    finally:
        if logged:
            try:
                ctx.state.log("command-end", detail={"exit": code, "api_calls": _api_counts(ctx),
                                                     "http_statuses": sorted({"%s:%d" % s for s in ctx.client.statuses})})
            except OSError:
                pass
    if out:
        print("\n".join(out), file=stdout)
    return code
