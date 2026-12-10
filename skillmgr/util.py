"""Small helpers: time, atomic JSON writes, redaction, frontmatter parsing."""
import datetime
import hashlib
import json
import os
import re
import tempfile

_SECRET_RE = re.compile(r"(gh[opsur]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,})")


def redact(text):
    """Defence in depth: the tool never handles tokens, but never log one either."""
    if text is None:
        return text
    return _SECRET_RE.sub("[redacted]", str(text))


def now_iso(clock=None):
    ts = clock() if clock else None
    if ts is None:
        dt = datetime.datetime.now().astimezone()
    else:
        dt = datetime.datetime.fromtimestamp(ts).astimezone()
    return dt.isoformat(timespec="seconds")


def parse_iso(value):
    """Parse ISO 8601 (with Z or offset). Returns epoch seconds or None."""
    if not value:
        return None
    try:
        v = value.replace("Z", "+00:00")
        dt = datetime.datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.timestamp()
    except (ValueError, TypeError):
        return None


def git_blob_sha1(data):
    """git hash-object for a blob: sha1(b"blob <size>\\0" + bytes)."""
    h = hashlib.sha1()
    h.update(b"blob %d\0" % len(data))
    h.update(data)
    return h.hexdigest()


def atomic_write_bytes(path, data):
    """Write to a temp file in the same folder, fsync, then os.replace."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".sm-tmp-", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, obj):
    data = (json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=False) + "\n").encode("utf-8")
    atomic_write_bytes(path, data)


def read_json(path, default=None):
    try:
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except FileNotFoundError:
        return default
    except (ValueError, UnicodeDecodeError):
        return default


def _unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        inner = v[1:-1]
        if v[0] == "'":
            return inner.replace("''", "'")
        try:
            return json.loads(v)
        except ValueError:
            return inner
    return v


def parse_frontmatter(text):
    """Minimal YAML-frontmatter reader for SKILL.md (no PyYAML).

    Returns (fields: dict, ok: bool). ok is False when there is no frontmatter
    block or name/description is missing. Supports `key: value`, quoted values
    and `>`/`|` block scalars; nested structures are kept as raw text.
    """
    if not text:
        return {}, False
    t = text.lstrip("\ufeff")
    lines = t.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, False
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return {}, False
    fields = {}
    i = 1
    while i < end:
        line = lines[i]
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*:\s?(.*)$", line)
        if not m or line[:1] in (" ", "\t"):
            i += 1
            continue
        key, val = m.group(1), m.group(2).rstrip()
        if val in (">", "|", ">-", "|-", ">+", "|+"):
            block = []
            i += 1
            while i < end and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                block.append(lines[i].strip())
                i += 1
            joiner = " " if val.startswith(">") else "\n"
            fields[key] = joiner.join(b for b in block).strip()
            continue
        fields[key] = _unquote(val)
        i += 1
    ok = bool(str(fields.get("name", "")).strip()) and bool(str(fields.get("description", "")).strip())
    return fields, ok
