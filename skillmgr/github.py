"""GitHub access: `gh api` (REST + GraphQL) and raw.githubusercontent.com GETs only.

Authentication is left entirely to `gh`: this module never reads credentials,
never opens gh's config files and never asks gh to print a credential.

Pacing (decision 7, design section 7):
  * code search: at least 7 s between starts (12 s in batch work), never more
    than 9 starts in any 60 s window, start times persisted in STATE_DIR so the
    rule holds across separate commands;
  * every response's X-RateLimit-* headers are trusted over our own counters:
    if Remaining <= 1 we wait for Reset before the next call to that bucket;
  * strictly serial requests.
Retry (design 7.3): 403/429 with Retry-After -> wait that long; with
Remaining 0 -> wait until Reset; otherwise (secondary limit) wait 62 s, then
124 s. At most 3 attempts per request, one spoken-safe message per command.
Network failures: up to 3 attempts with 2 s and 6 s back-off.
An answer whose JSON body is cut short or otherwise unreadable (when the caller
asks for `expect_json`) is retried on the same path, with the same attempt
limit and back-off, and then fails as a NetworkError.
"""
import base64
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from .errors import AuthError, GitHubError, NetworkError, NotFound, RateLimited

USER_AGENT = "skill-manager"
CODE_SEARCH_SPACING = 7.0
CODE_SEARCH_BATCH_SPACING = 12.0
CODE_SEARCH_WINDOW = 60.0
CODE_SEARCH_WINDOW_MAX = 9
SEARCH_SPACING = 2.5
SECONDARY_WAIT = 62.0
MAX_ATTEMPTS = 3
NETWORK_BACKOFF = (2.0, 6.0, 18.0)
MAX_SLEEP = 300.0
SLOW_DOWN_MESSAGE = "GitHub asked me to slow down; waiting about a minute."


class Response:
    def __init__(self, status, headers=None, body=b""):
        self.status = int(status)
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.body = body if isinstance(body, bytes) else (body or "").encode("utf-8")

    def json(self):
        if not self.body.strip():
            return None
        return json.loads(self.body.decode("utf-8"))

    def json_dict_ok(self):
        """True when the body is complete, valid UTF-8 JSON holding an object.

        A cut-short body (the connection dropped mid-answer) fails here, so the
        caller can treat it like any other network failure instead of crashing.
        """
        try:
            return isinstance(self.json(), dict)
        except ValueError:  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
            return False

    def header_int(self, name):
        v = self.headers.get(name.lower())
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    def message(self):
        try:
            d = self.json()
            if isinstance(d, dict):
                return str(d.get("message", ""))
        except ValueError:
            pass
        return ""


def parse_gh_include_output(raw):
    """Split `gh api -i` stdout into (status, headers, body)."""
    m = re.match(rb"HTTP/[0-9.]+ (\d{3})[^\n]*\n", raw)
    if not m:
        return None
    pos = m.end()
    headers = {}
    while True:
        nl = raw.find(b"\n", pos)
        if nl == -1:
            line, pos = raw[pos:], len(raw)
        else:
            line, pos = raw[pos:nl], nl + 1
        line = line.rstrip(b"\r")
        if not line:
            break
        if b":" in line:
            k, v = line.split(b":", 1)
            headers[k.decode("latin-1").strip().lower()] = v.decode("latin-1").strip()
        if nl == -1:
            break
    return int(m.group(1)), headers, raw[pos:]


class GhBackend:
    """Runs `gh api`. The only process this tool ever starts is gh."""

    def __init__(self, gh_path=None, timeout=120):
        self.gh_path = gh_path or os.environ.get("SKILL_MANAGER_GH") or shutil.which("gh")
        self.timeout = timeout

    def _env(self):
        env = dict(os.environ)
        env["GH_PROMPT_DISABLED"] = "1"
        env["GH_NO_UPDATE_NOTIFIER"] = "1"
        env["NO_COLOR"] = "1"
        env["GH_PAGER"] = ""
        return env

    def request(self, method, path, params=None, headers=None, body=None):
        if os.environ.get("SKILL_MANAGER_OFFLINE") == "1":
            raise NetworkError("Offline mode is on (SKILL_MANAGER_OFFLINE=1); no GitHub calls are made.")
        if not self.gh_path:
            raise GitHubError("The GitHub CLI (gh) was not found on this computer.")
        args = [self.gh_path, "api", "-i", "--method", method, path]
        for k, v in (params or []):
            args += ["-f", "%s=%s" % (k, v)]
        for k, v in (headers or {}).items():
            args += ["-H", "%s: %s" % (k, v)]
        stdin = None
        if body is not None:
            args += ["--input", "-"]
            stdin = body if isinstance(body, bytes) else body.encode("utf-8")
        try:
            proc = subprocess.run(args, input=stdin, capture_output=True, env=self._env(), timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise NetworkError("GitHub did not answer in time.")
        except OSError as e:
            raise GitHubError("Could not start gh: %s" % e)
        parsed = parse_gh_include_output(proc.stdout)
        if parsed:
            status, hdrs, data = parsed
            return Response(status, hdrs, data)
        err = proc.stderr.decode("utf-8", "replace")
        m = re.search(r"HTTP (\d{3})", err)
        if m:
            return Response(int(m.group(1)), {}, json.dumps({"message": err.strip()[:300]}))
        raise NetworkError("Can't reach GitHub (%s)." % (err.strip().splitlines() or ["no answer"])[-1][:200])

    def raw_get(self, owner_repo, ref, path, timeout=60):
        if os.environ.get("SKILL_MANAGER_OFFLINE") == "1":
            raise NetworkError("Offline mode is on.")
        url = "https://raw.githubusercontent.com/%s/%s/%s" % (
            owner_repo, ref, "/".join(urllib.parse.quote(p, safe="") for p in path.split("/")))
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return Response(r.status, dict(r.headers), r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, dict(e.headers or {}), b"")
        except (urllib.error.URLError, OSError) as e:
            raise NetworkError("Can't reach raw.githubusercontent.com (%s)." % e)


def is_rate_limited(resp):
    if resp.status == 429:
        return True
    if resp.status != 403:
        return False
    if resp.headers.get("retry-after") is not None:
        return True
    if resp.header_int("x-ratelimit-remaining") == 0:
        return True
    msg = resp.message().lower()
    return "rate limit" in msg or "secondary" in msg or "abuse" in msg


class Limiter:
    """Client-side limiter. State is persisted through `store` (a State or None)."""

    def __init__(self, store=None, clock=time.time, sleep=time.sleep):
        self.store = store
        self.clock = clock
        self.sleep = sleep
        data = (store.load("ratelimit.json", {}) if store else {}) or {}
        self.cs_starts = [float(t) for t in data.get("code_search_starts", [])]
        self.query_starts = [float(t) for t in data.get("query_starts", [])]
        self.last_start = {k: float(v) for k, v in data.get("last_start", {}).items()}
        self.resources = data.get("resources", {})
        self.batch = False
        self.spacing = {"code_search": CODE_SEARCH_SPACING, "search": SEARCH_SPACING, "core": 0.0, "graphql": 0.0, "raw": 0.0}
        self.slept = []

    def persist(self):
        if not self.store:
            return
        now = self.clock()
        self.store.save("ratelimit.json", {
            "code_search_starts": [t for t in self.cs_starts if now - t < 3600][-50:],
            "query_starts": [t for t in self.query_starts if now - t < 3600][-50:],
            "last_start": self.last_start,
            "resources": self.resources,
        }, log=False)

    def note_query(self):
        """Called once per search query. More than one query in a minute = batch (design 7.4)."""
        now = self.clock()
        recent = [t for t in self.query_starts if now - t < 60]
        self.batch = self.batch or bool(recent)
        self.query_starts.append(now)
        self.persist()
        return self.batch

    def _wait(self, seconds):
        if seconds > 0:
            self.slept.append(round(seconds, 3))
            self.sleep(seconds)

    def wait_needed(self, bucket):
        now = self.clock()
        waits = [0.0]
        spacing = self.spacing.get(bucket, 0.0)
        if bucket == "code_search" and self.batch:
            spacing = CODE_SEARCH_BATCH_SPACING
        last = self.last_start.get(bucket)
        if last is not None and spacing:
            waits.append(last + spacing - now)
        if bucket == "code_search":
            window = sorted(t for t in self.cs_starts if now - t < CODE_SEARCH_WINDOW)
            if len(window) >= CODE_SEARCH_WINDOW_MAX:
                waits.append(window[-CODE_SEARCH_WINDOW_MAX] + CODE_SEARCH_WINDOW - now)
        res = self.resources.get(bucket)
        if res and res.get("remaining") is not None and res.get("reset"):
            if int(res["remaining"]) <= 1 and float(res["reset"]) > now:
                waits.append(float(res["reset"]) + 1 - now)
        return max(waits)

    def before(self, bucket):
        wait = self.wait_needed(bucket)
        if wait > MAX_SLEEP:
            raise RateLimited("GitHub is rate-limiting; try again in about %d minutes." % max(1, round(wait / 60)))
        self._wait(wait)
        now = self.clock()
        self.last_start[bucket] = now
        if bucket == "code_search":
            self.cs_starts.append(now)
            self.persist()

    def after(self, bucket, resp):
        resource = resp.headers.get("x-ratelimit-resource") or bucket
        rem = resp.header_int("x-ratelimit-remaining")
        reset = resp.header_int("x-ratelimit-reset")
        if rem is not None:
            self.resources[resource] = {"remaining": rem, "reset": reset, "seen": self.clock()}
            if resource == "code_search" or bucket == "code_search":
                self.persist()


class Client:
    """Paced, retrying, serial GitHub client with per-bucket call counts."""

    def __init__(self, backend=None, store=None, clock=time.time, sleep=time.sleep, notify=None):
        self.backend = backend or GhBackend()
        self.store = store
        self.clock = clock
        self.sleep = sleep
        self.limiter = Limiter(store, clock, sleep)
        self.counts = {}
        self.statuses = []
        self.messages = []
        self._notify = notify
        self._notified = False

    def notify_once(self, text):
        if self._notified:
            return
        self._notified = True
        self.messages.append(text)
        if self._notify:
            self._notify(text)

    def _count(self, bucket):
        self.counts[bucket] = self.counts.get(bucket, 0) + 1

    def _call(self, bucket, fn, expect_json=False):
        attempt = 0
        secondary = SECONDARY_WAIT
        net_try = 0
        while True:
            self.limiter.before(bucket)
            try:
                resp = fn()
            except NetworkError:
                net_try += 1
                if net_try >= MAX_ATTEMPTS:
                    raise
                self.limiter._wait(NETWORK_BACKOFF[net_try - 1])
                continue
            self._count(bucket)
            self.statuses.append((bucket, resp.status))
            self.limiter.after(bucket, resp)
            if resp.status == 401:
                raise AuthError("The GitHub login on this computer is missing or expired. "
                                "I did not try to log in; please hand this back to Mary.")
            if is_rate_limited(resp):
                attempt += 1
                if attempt >= MAX_ATTEMPTS:
                    wait = self._limit_wait(resp, secondary)
                    raise RateLimited("GitHub is rate-limiting; try again in about %d minutes."
                                      % max(1, round(wait / 60)))
                wait = self._limit_wait(resp, secondary)
                if resp.headers.get("retry-after") is None and resp.header_int("x-ratelimit-remaining") != 0:
                    secondary *= 2
                if wait > MAX_SLEEP:
                    raise RateLimited("GitHub is rate-limiting; try again in about %d minutes."
                                      % max(1, round(wait / 60)))
                self.notify_once(SLOW_DOWN_MESSAGE)
                self.limiter._wait(wait)
                continue
            if expect_json and resp.status == 200 and not resp.json_dict_ok():
                # Cut-short or unreadable body: same retry path as a network failure.
                net_try += 1
                if net_try >= MAX_ATTEMPTS:
                    raise NetworkError("GitHub sent an incomplete answer that could not be read.")
                self.limiter._wait(NETWORK_BACKOFF[net_try - 1])
                continue
            return resp

    def _limit_wait(self, resp, secondary):
        ra = resp.headers.get("retry-after")
        if ra is not None:
            try:
                return float(ra) + 1
            except ValueError:
                pass
        if resp.header_int("x-ratelimit-remaining") == 0 and resp.header_int("x-ratelimit-reset"):
            return max(1.0, resp.header_int("x-ratelimit-reset") + 1 - self.clock())
        return secondary

    # --- public calls
    def rest(self, path, params=None, headers=None, bucket="core", ok=(200,), expect_json=False):
        resp = self._call(bucket, lambda: self.backend.request("GET", path, params, headers),
                          expect_json=expect_json)
        if resp.status == 404:
            raise NotFound("Not found on GitHub (or private): %s" % path.split("?")[0])
        if resp.status not in ok:
            raise GitHubError("GitHub answered HTTP %d for %s. %s" % (resp.status, path.split("?")[0], resp.message()[:200]))
        return resp

    def code_search(self, query, page, per_page=100):
        return self.rest("search/code", [("q", query), ("per_page", str(per_page)), ("page", str(page))],
                         bucket="code_search")

    def repo_search(self, query, page, per_page=100, etag=None):
        headers = {"If-None-Match": etag} if etag else None
        return self.rest("search/repositories", [("q", query), ("sort", "stars"), ("order", "desc"),
                                                 ("per_page", str(per_page)), ("page", str(page))],
                         headers=headers, bucket="search", ok=(200, 304), expect_json=True)

    def rate_limit(self):
        resp = self._call("rate_limit", lambda: self.backend.request("GET", "rate_limit"))
        if resp.status != 200:
            return None
        return (resp.json() or {}).get("resources", {})

    def graphql(self, query, variables=None):
        """Returns (data, errors). Partial errors keep the resolved aliases."""
        body = json.dumps({"query": query, "variables": variables or {}})
        resp = self._call("graphql", lambda: self.backend.request("POST", "graphql", None, None, body))
        if resp.status != 200:
            raise GitHubError("GitHub GraphQL answered HTTP %d. %s" % (resp.status, resp.message()[:200]))
        d = resp.json() or {}
        errors = d.get("errors") or []
        data = d.get("data")
        if data is None and errors:
            msg = "; ".join(str(e.get("message", "")) for e in errors[:3])
            if any((e.get("type") == "NOT_FOUND") for e in errors):
                raise NotFound("Not found on GitHub (or private): %s" % msg[:200])
            if any((e.get("type") == "RATE_LIMITED") for e in errors):
                raise RateLimited("GitHub is rate-limiting; try again in a few minutes.")
            raise GitHubError("GitHub GraphQL error: %s" % msg[:300])
        return data or {}, errors

    def file_bytes(self, owner_repo, ref, path, blob_sha):
        """File bytes at a pinned commit: raw.githubusercontent.com first,
        blobs API (core bucket) as fallback (design 6.4 methods A and C)."""
        try:
            resp = self._call("raw", lambda: self.backend.raw_get(owner_repo, ref, path))
            if resp.status == 200:
                return resp.body, "raw"
        except (NetworkError, RateLimited):
            pass
        resp = self.rest("repos/%s/git/blobs/%s" % (owner_repo, blob_sha))
        d = resp.json() or {}
        if d.get("encoding") == "base64":
            return base64.b64decode(d.get("content", "")), "blobs-api"
        return (d.get("content") or "").encode("utf-8"), "blobs-api"
