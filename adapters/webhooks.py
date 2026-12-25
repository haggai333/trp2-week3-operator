"""Standard Webhooks check for the HTTPS path (standardwebhooks.com): HMAC-SHA256 over "{id}.{timestamp}.{body}".
The live run uses the relay, where nothing is signed; this file protects the endpoint only if it is ever put behind HTTPS."""
from __future__ import annotations

import base64, binascii, hashlib, hmac, time

TOLERANCE_S = 300


class BadSignature(Exception):
    pass


def sign(secret: str, msg_id: str, timestamp: int, body: bytes) -> str:
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
    except (binascii.Error, ValueError):
        raise BadSignature("the endpoint secret is not a whsec_ secret") from None
    mac = hmac.new(key, f"{msg_id}.{timestamp}.".encode() + body, hashlib.sha256)
    return "v1," + base64.b64encode(mac.digest()).decode()


def verify(secret: str, headers, body: bytes, now: float | None = None) -> str:
    """-> the webhook-id. Raises BadSignature. The header may hold several signatures, separated by spaces."""
    msg_id, stamp, given = (headers.get(f"webhook-{k}") or "" for k in ("id", "timestamp", "signature"))
    if not (msg_id and stamp and given):
        raise BadSignature("a webhook header is missing")
    if not (stamp.isascii() and stamp.isdigit()):
        raise BadSignature("the timestamp is not a number")
    if abs((time.time() if now is None else now) - int(stamp)) > TOLERANCE_S:
        raise BadSignature("the timestamp is more than 5 minutes off")
    want = sign(secret, msg_id, int(stamp), body).encode()
    if not any(hmac.compare_digest(want, g.encode("utf-8", "replace")) for g in given.split()):
        raise BadSignature("no signature matches")
    return msg_id
