"""STATE_DIR (~/.skill-manager, %USERPROFILE%\\.skill-manager on Windows).

Layout:
    catalog.json       cached catalog of high-star skill repos (decisions 20, 21)
    extra-seeds.txt    extra seed repos, one owner/repo per line (G11)
    last-search.json   last search, so "number 2" and "more" work later (R-3)
    ratelimit.json     recent code-search start times and last rate headers
    actions.log        audit log, one JSON object per line (R-8, plan 2.7)
    trash/<time>/<cli>/<skill>   uninstalled / replaced skill folders (never purged)
    staging/           temporary download folder for installs
"""
import json
import os

from . import util


class State:
    def __init__(self, path, clock=None):
        self.path = os.path.abspath(path)
        self.clock = clock
        self._command = None
        self._argv = []

    # files
    def file(self, name):
        return os.path.join(self.path, name)

    def ensure(self):
        os.makedirs(self.path, exist_ok=True)

    def load(self, name, default=None):
        return util.read_json(self.file(name), default)

    def save(self, name, obj, log=True):
        self.ensure()
        util.atomic_write_json(self.file(name), obj)
        if log:
            self.log("state-write", path=self.file(name))

    # extra seeds
    def extra_seeds(self):
        try:
            with open(self.file("extra-seeds.txt"), "r", encoding="utf-8") as f:
                lines = [ln.split("#", 1)[0].strip() for ln in f]
        except FileNotFoundError:
            return []
        out = []
        for ln in lines:
            if ln and ln.count("/") == 1 and ln.lower() not in [x.lower() for x in out]:
                out.append(ln)
        return out

    def write_extra_seeds(self, seeds):
        self.ensure()
        body = "# Extra seed repos for the Skill Manager catalog, one owner/repo per line.\n"
        body += "".join(s + "\n" for s in seeds)
        util.atomic_write_bytes(self.file("extra-seeds.txt"), body.encode("utf-8"))
        self.log("state-write", path=self.file("extra-seeds.txt"), detail={"seeds": seeds})

    # audit log
    def begin(self, command, argv):
        self._command = command
        self._argv = list(argv)

    def log(self, action, path=None, detail=None):
        """Append one line to actions.log. Every write, move or delete calls this."""
        self.ensure()
        entry = {
            "time": util.now_iso(self.clock),
            "pid": os.getpid(),
            "command": self._command,
            "action": action,
        }
        if path is not None:
            entry["path"] = str(path)
        if detail:
            entry["detail"] = detail
        if action == "command-start":
            entry["argv"] = self._argv
        line = util.redact(json.dumps(entry, ensure_ascii=False))
        with open(self.file("actions.log"), "a", encoding="utf-8", newline="\n") as f:
            f.write(line + "\n")

    def read_log(self):
        try:
            with open(self.file("actions.log"), "r", encoding="utf-8") as f:
                return [json.loads(ln) for ln in f if ln.strip()]
        except FileNotFoundError:
            return []
