"""Redact secrets and tokens before anything is written to disk. Reused from the Week 2 harness (harness/redact.py);
only the start values changed: secrets are registered with add_secret instead of being read from a config module."""
import json, re, threading

TOKEN_KEYS = re.compile(r"(token|secret|api[_-]?key|authorization|password|bearer)", re.I)
_extra: list[str] = []
_lock = threading.Lock()


def add_secret(s: str):
    """Register a runtime secret (the relay key, a world token) so that its value is scrubbed everywhere."""
    if s and len(s) >= 12 and s not in _extra:       # short check values such as "a" must not be treated as secrets
        _extra.append(s)


def redact(obj):
    if isinstance(obj, dict):
        return {k: ("<redacted>" if TOKEN_KEYS.search(str(k)) and v else redact(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact(v) for v in obj]
    if isinstance(obj, str):
        for s in _extra:
            obj = obj.replace(s, "<redacted>")
        return re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}", "Bearer <redacted>", obj)
    return obj


def jsonl(path, record: dict):
    with _lock, open(path, "a") as f:
        f.write(json.dumps(redact(record), default=str) + "\n")


def shape(v, depth=0):
    """Field names and types only, never a value."""
    if isinstance(v, dict):
        return {str(k): shape(x, depth + 1) for k, x in v.items()} if depth < 8 else "object"
    if isinstance(v, list):
        return [shape(v[0], depth + 1)] if v else []
    return {"str": "string", "NoneType": "null"}.get(type(v).__name__, type(v).__name__)
