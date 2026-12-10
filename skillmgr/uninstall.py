"""uninstall: dry run by default; real removal only with --yes-raymond "<quote>".

Decision 15: every uninstall needs Raymond's explicit yes, every time,
including skills this tool installed. The folder is MOVED to
STATE_DIR/trash/<time>/<cli>/<skill> (outside every CLI folder) and logged; the
trash is never purged by the tool. Product-managed folders, links, anything
outside the CLI skill root, and names with separators are always refused.
"""
import os

from . import install as I
from . import paths as P
from . import record as R
from .errors import NotFound, Refused


def uninstall(ctx, cli, name, home, yes_raymond=None):
    prob = P.skill_name_problem(name, cli)
    if prob:
        raise Refused("I will not remove '%s': %s. Nothing was changed." % (name, prob))
    root = str(P.skill_root(cli, home))
    cfg = str(P.config_dir(cli, home))
    for p in (cfg, root):
        if os.path.lexists(p) and P.is_link_or_junction(p):
            raise Refused("%s is a link; I only work in real folders. Nothing was changed." % p)
    target = os.path.join(root, name)
    if not os.path.lexists(target):
        raise NotFound("%s has no skill named '%s' (%s)." % (P.CLI_LABEL[cli], name, target))
    if P.is_link_or_junction(target):
        raise Refused("%s is a link; I never remove links. Nothing was changed." % target)
    if not os.path.isdir(target):
        raise Refused("%s is not a folder. Nothing was changed." % target)
    if not P.real_within(target, root) or os.path.dirname(os.path.realpath(target)) != os.path.realpath(root):
        raise Refused("%s is outside the %s skill folder. Nothing was changed." % (target, P.CLI_LABEL[cli]))
    for dirpath, dirnames, filenames in os.walk(target):
        for n in dirnames + filenames:
            if P.is_link_or_junction(os.path.join(dirpath, n)):
                raise Refused("%s contains a link (%s); I will not move it. Nothing was changed."
                              % (target, os.path.join(dirpath, n)))
    rec, _ = R.read(target)
    trash = os.path.join(I.trash_dir(ctx.state, ctx.clock), cli, name)
    plan = {"schema": "skill-manager/uninstall/1", "cli": cli, "name": name, "path": target,
            "trash_path": trash, "recorded": bool(rec), "source": rec.get("repo_full_name") if rec else None,
            "dry_run": True, "done": False}
    if not (yes_raymond and len(yes_raymond.strip()) >= 2):
        plan["message"] = ("Dry run: this would move %s to %s. Removing a skill needs Raymond's explicit yes; "
                           "rerun with --yes-raymond \"<his words>\"." % (target, trash))
        return plan
    I.move_folder(target, trash, ctx.state, "uninstall-move-to-trash")
    ctx.state.log("uninstall", path=target, detail={"cli": cli, "name": name, "trash": trash,
                                                   "raymond_yes": yes_raymond.strip()[:300]})
    plan.update(dry_run=False, done=True, message="Moved %s to the trash at %s." % (target, trash))
    return plan
