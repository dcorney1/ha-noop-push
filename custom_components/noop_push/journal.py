"""Journal entries sent from Home Assistant to NOOP as a signed Android broadcast.

The forked NOOP app verifies an HMAC keyed from the push bearer token, so only this integration
(which issued that token) can write. See docs/JOURNAL_INTENT.md in the fork for the contract.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from urllib.parse import quote

from .const import JOURNAL_ACTION, JOURNAL_KEY_LABEL, JOURNAL_RECEIVER_CLASS

OUNCE_ML = 29.5735  # US fluid ounce


def norm_question(question: str) -> str:
    """NOOP's question identity: whitespace collapsed, trimmed, lower-cased."""
    return " ".join(question.split()).lower()


def derive_key(token: str) -> bytes:
    """HMAC-SHA256(token, label): the signing key both ends compute from the push token."""
    return hmac.new(token.encode("utf-8"), JOURNAL_KEY_LABEL, hashlib.sha256).digest()


def sign(key: bytes, payload: str) -> str:
    """Lowercase hex HMAC-SHA256 of the payload's UTF-8 bytes."""
    return hmac.new(key, payload.encode("utf-8"), hashlib.sha256).hexdigest()


def build_payload(
    *,
    op: str,
    day: str,
    question: str,
    ts_ms: int,
    yes: bool | None = None,
    value: float | None = None,
    notes: str | None = None,
    include_notes: bool = False,
) -> str:
    """Compact JSON payload. Notes are sent only when asked, so NOOP keeps an existing note otherwise."""
    body: dict[str, Any] = {"v": 1, "op": op, "day": day, "question": question}
    if op == "set":
        body["yes"] = bool(yes)
        if value is not None:
            body["value"] = value
        if include_notes:
            body["notes"] = notes
    body["ts"] = ts_ms
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def build_water_payload(*, day: str, ml: int, entry_id: str, ts_ms: int) -> str:
    """Compact JSON payload adding (ml > 0) or removing (ml < 0) water on NOOP's Hydration tracker."""
    body = {"v": 1, "op": "water", "day": day, "ml": ml, "id": entry_id, "ts": ts_ms}
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def to_ml(amount: float, unit: str) -> int:
    """Whole millilitres, which is what NOOP's Hydration tracker stores."""
    return round(amount * OUNCE_ML) if unit == "oz" else round(amount)


def notify_data(package: str, payload: str, signature: str) -> dict[str, Any]:
    """The `data` block for the companion app's command_broadcast_intent notification.

    The companion app splits intent_extras on "," and ":", so the payload is URL-encoded and
    typed as `urlencoded` (decoded on the phone); the signature is typed as a String so a
    signature made only of digits is never turned into a number.
    """
    return {
        "intent_package_name": package,
        "intent_class_name": JOURNAL_RECEIVER_CLASS,
        "intent_action": JOURNAL_ACTION,
        "intent_extras": f"payload:{quote(payload, safe='')}:urlencoded,sig:{signature}:String",
    }


def matches(record: dict[str, Any] | None, desired: dict[str, Any]) -> bool:
    """Whether a mirrored journal record reflects what Home Assistant asked for."""
    if desired["op"] == "delete":
        return record is None
    if record is None:
        return False
    data = record["data"]
    if bool(data.get("answeredYes")) != desired["yes"]:
        return False
    if desired.get("value") is not None and data.get("numericValue") != desired["value"]:
        return False
    return True
