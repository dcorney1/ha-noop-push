"""NOOP self-hosted push protocol 1.0: request parsing and validation.

Pure Python with no Home Assistant imports, so the wire rules can be tested on their own.
The contract is NOOP's docs/PUSH_PROTOCOL.md; anything malformed is refused rather than guessed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
import hashlib
import json
import math
import re
from typing import Any
import uuid
import zlib

from .const import MAX_DECODED_BYTES, MAX_RECORDS, MAX_WIRE_BYTES, PROTOCOL_VERSION

APPEND = "append"
REPLACE = "replace_window"

# stream -> (delivery, key columns, data columns, window selector)
REGISTRY: dict[str, tuple[str, list[str], list[str], str | None]] = {
    "hrSample": (APPEND, ["ts"], ["bpm"], None),
    "rrInterval": (APPEND, ["ts", "rrMs", "seq"], ["ord", "srcChannel", "tsSuspect"], None),
    "event": (APPEND, ["ts", "kind"], ["payloadJSON"], None),
    "battery": (APPEND, ["ts"], ["soc", "mv", "charging"], None),
    "spo2Sample": (APPEND, ["ts"], ["red", "ir"], None),
    "skinTempSample": (APPEND, ["ts"], ["raw", "aux1Raw", "aux2Raw"], None),
    "respSample": (APPEND, ["ts"], ["raw"], None),
    "gravitySample": (APPEND, ["ts"], ["x", "y", "z", "dynAccel"], None),
    "dailyMetric": (
        REPLACE,
        ["day"],
        [
            "totalSleepMin", "efficiency", "deepMin", "remMin", "lightMin", "disturbances",
            "restingHr", "avgHrv", "recovery", "strain", "exerciseCount", "spo2Pct",
            "skinTempDevC", "respRateBpm", "steps", "activeKcalEst", "spo2Red", "spo2Ir",
        ],
        "day",
    ),
    "sleepSession": (
        REPLACE,
        ["startTs"],
        [
            "endTs", "efficiency", "restingHr", "avgHrv", "stagesJSON", "userEdited",
            "startTsAdjusted", "motionJSON", "sleepStateJSON", "stagingSparse",
        ],
        "startTs",
    ),
    "workout": (
        REPLACE,
        ["startTs", "sport"],
        [
            "endTs", "source", "durationS", "energyKcal", "avgHr", "maxHr", "strain",
            "distanceM", "zonesJSON", "notes", "routePolyline", "steps",
        ],
        "startTs",
    ),
    "journal": (REPLACE, ["day", "question"], ["answeredYes", "notes", "numericValue"], "day"),
}

# Column types. "int" = JSON integer, "num" = finite JSON number, "str", "bool", "day" = YYYY-MM-DD.
# A trailing "?" allows null. Columns not listed are nullable numbers. Only natural-key columns are
# held to integers: NOOP stores some data columns (e.g. workout durationS) as decimals.
_TYPES: dict[str, dict[str, str]] = {
    "hrSample": {"ts": "int", "bpm": "num"},
    "rrInterval": {"ts": "int", "rrMs": "int", "seq": "int"},
    "event": {"ts": "int", "kind": "str", "payloadJSON": "str"},
    "battery": {"ts": "int", "charging": "bool?"},
    "spo2Sample": {"ts": "int", "red": "num", "ir": "num"},
    "skinTempSample": {"ts": "int", "raw": "num"},
    "respSample": {"ts": "int", "raw": "num"},
    "gravitySample": {"ts": "int", "x": "num", "y": "num", "z": "num"},
    "dailyMetric": {"day": "day"},
    "sleepSession": {
        "startTs": "int", "endTs": "num", "stagesJSON": "str?", "userEdited": "bool",
        "motionJSON": "str?", "sleepStateJSON": "str?", "stagingSparse": "bool?",
    },
    "workout": {
        "startTs": "int", "sport": "str", "endTs": "num", "source": "str",
        "zonesJSON": "str?", "notes": "str?", "routePolyline": "str?",
    },
    "journal": {"day": "day", "question": "str", "answeredYes": "bool", "notes": "str?", "numericValue": "num?"},
}

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


class ProtocolError(Exception):
    """A request the receiver refuses, with the HTTP status and a machine-readable code."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def error_body(code: str) -> dict[str, Any]:
    """Bounded machine-readable error body NOOP may display."""
    return {"type": "error", "protocolVersion": PROTOCOL_VERSION, "code": code}


def capabilities(receiver_state_id: str, streams: list[str]) -> dict[str, Any]:
    """The capability document for an authenticated GET."""
    return {
        "type": "capabilities",
        "protocolVersion": PROTOCOL_VERSION,
        "receiverStateId": receiver_state_id,
        "streams": list(streams),
    }


def negotiate(accept_header: str | None) -> str:
    """Pick the protocol version from NOOP-Push-Accept-Version, in the sender's preference order."""
    if accept_header is None or not accept_header.strip():
        return PROTOCOL_VERSION
    offered = [part.strip() for part in accept_header.split(",") if part.strip()]
    if PROTOCOL_VERSION in offered:
        return PROTOCOL_VERSION
    raise ProtocolError(406, "unsupported_version")


def decode_body(raw: bytes, content_encoding: str | None) -> bytes:
    """Return the decoded NDJSON entity, enforcing both the wire and decoded size limits."""
    encoding = (content_encoding or "identity").strip().lower()
    if encoding not in ("identity", "gzip"):
        raise ProtocolError(415, "unsupported_content_encoding")
    if len(raw) > MAX_WIRE_BYTES:
        raise ProtocolError(413, "body_too_large")
    # The web server may already have undone the gzip coding; NDJSON never starts with the gzip magic.
    if raw[:2] == b"\x1f\x8b":
        decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        try:
            decoded = decompressor.decompress(raw, MAX_DECODED_BYTES + 1)
        except zlib.error as err:
            raise ProtocolError(400, "bad_gzip") from err
        if len(decoded) > MAX_DECODED_BYTES or decompressor.unconsumed_tail:
            raise ProtocolError(413, "body_too_large")
        if not decompressor.eof:
            raise ProtocolError(400, "bad_gzip")
        return decoded
    if len(raw) > MAX_DECODED_BYTES:
        raise ProtocolError(413, "body_too_large")
    return raw


@dataclass
class Batch:
    """A validated request batch."""

    stream: str
    delivery: str
    batch_id: str
    source_id: str
    device_id: str
    record_count: int
    start_cursor: dict[str, Any] | None
    end_cursor: dict[str, Any] | None
    window: dict[str, Any] | None
    records: list[dict[str, Any]] = field(default_factory=list)
    body_sha256: str = ""

    @property
    def replacement_id(self) -> str | None:
        return self.window["replacementId"] if self.window else None

    def ack(self) -> dict[str, Any]:
        """The exact acknowledgement NOOP requires for this batch."""
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "batchId": self.batch_id,
            "stream": self.stream,
            "deviceId": self.device_id,
            "endCursor": self.end_cursor,
            "acceptedRows": self.record_count,
            "status": "accepted",
        }


def key_string(stream: str, key: dict[str, Any]) -> str:
    """Stable identity of a natural key, in registry column order."""
    columns = REGISTRY[stream][1]
    return json.dumps([key[c] for c in columns], ensure_ascii=False, separators=(",", ":"))


def selector_value(stream: str, record: dict[str, Any]) -> Any:
    """The window selector value of a record (its day or startTs)."""
    selector = REGISTRY[stream][3]
    return record["key"][selector]


def in_window(value: Any, window: dict[str, Any]) -> bool:
    """Half-open window membership: startInclusive <= value < endExclusive."""
    return window["startInclusive"] <= value < window["endExclusive"]


def parse_batch(body: bytes, accepted_streams: list[str] | set[str]) -> Batch:
    """Parse and validate one decoded NDJSON batch."""
    if len(body) > MAX_DECODED_BYTES:
        raise ProtocolError(413, "body_too_large")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as err:
        raise ProtocolError(400, "not_utf8") from err
    if text.startswith("﻿") or not text.endswith("\n"):
        raise ProtocolError(400, "bad_framing")
    lines = text[:-1].split("\n")
    if any(line == "" for line in lines):
        raise ProtocolError(400, "bad_framing")

    header = _load_object(lines[0])
    if header.get("type") != "batch":
        raise ProtocolError(400, "bad_header")
    if header.get("protocolVersion") != PROTOCOL_VERSION:
        raise ProtocolError(422, "unsupported_version")
    for name in ("batchId", "sourceId"):
        if not _is_uuid(header.get(name)):
            raise ProtocolError(400, "bad_header")
    device_id = header.get("deviceId")
    if not isinstance(device_id, str) or not device_id:
        raise ProtocolError(400, "bad_header")
    stream = header.get("stream")
    if not isinstance(stream, str) or stream not in REGISTRY:
        raise ProtocolError(422, "unknown_stream")
    if stream not in accepted_streams:
        raise ProtocolError(422, "stream_not_accepted")
    delivery, key_columns, data_columns, selector = REGISTRY[stream]
    if header.get("delivery") != delivery:
        raise ProtocolError(422, "wrong_delivery")
    count = header.get("recordCount")
    if type(count) is not int or not 0 <= count <= MAX_RECORDS:
        raise ProtocolError(400, "bad_header")
    if len(lines) - 1 != count:
        raise ProtocolError(400, "record_count_mismatch")
    for name in ("startCursor", "endCursor"):
        if name not in header:
            raise ProtocolError(400, "bad_header")

    start_cursor = header["startCursor"]
    end_cursor = header["endCursor"]
    window: dict[str, Any] | None = None
    if delivery == APPEND:
        if "window" in header or count < 1:
            raise ProtocolError(400, "bad_header")
        if start_cursor is not None:
            _check_cursor(start_cursor)
        _check_cursor(end_cursor)
        if start_cursor is not None and start_cursor["rowId"] >= end_cursor["rowId"]:
            raise ProtocolError(400, "bad_cursor")
    else:
        if start_cursor is not None or end_cursor is not None:
            raise ProtocolError(400, "bad_cursor")
        window = _check_window(header.get("window"), selector)
        if count == 0 and window["parts"] != 1:
            raise ProtocolError(400, "bad_window")

    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    types = _TYPES.get(stream, {})
    for line in lines[1:]:
        record = _load_object(line)
        if record.get("type") != "record":
            raise ProtocolError(400, "bad_record")
        key = record.get("key")
        data = record.get("data")
        if not isinstance(key, dict) or not isinstance(data, dict):
            raise ProtocolError(400, "bad_record")
        if set(key) != set(key_columns):
            raise ProtocolError(422, "invalid_record")
        if not set(data_columns) <= set(data):
            raise ProtocolError(422, "invalid_record")
        for column in key_columns:
            _check_type(key[column], types.get(column, "num"), nullable_ok=False)
        for column in data_columns:
            _check_type(data[column], types.get(column, "num?"), nullable_ok=True)
        identity = key_string(stream, key)
        if identity in seen:
            raise ProtocolError(400, "duplicate_key")
        seen.add(identity)
        entry = {"key": {c: key[c] for c in key_columns}, "data": dict(data)}
        if window is not None and not in_window(selector_value(stream, entry), window):
            raise ProtocolError(422, "record_outside_window")
        records.append(entry)

    return Batch(
        stream=stream,
        delivery=delivery,
        batch_id=header["batchId"],
        source_id=header["sourceId"],
        device_id=device_id,
        record_count=count,
        start_cursor=start_cursor,
        end_cursor=end_cursor,
        window=window,
        records=records,
        body_sha256=hashlib.sha256(body).hexdigest(),
    )


def _load_object(line: str) -> dict[str, Any]:
    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for name, value in pairs:
            if name in out:
                raise ProtocolError(400, "duplicate_member")
            out[name] = value
        return out

    def no_constants(name: str) -> Any:
        raise ProtocolError(400, "non_finite_number")

    try:
        value = json.loads(line, object_pairs_hook=no_duplicates, parse_constant=no_constants)
    except ProtocolError:
        raise
    except ValueError as err:
        raise ProtocolError(400, "bad_json") from err
    if not isinstance(value, dict):
        raise ProtocolError(400, "bad_json")
    return value


def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str) or not _UUID_RE.fullmatch(value):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _check_cursor(cursor: Any) -> None:
    if not isinstance(cursor, dict):
        raise ProtocolError(400, "bad_cursor")
    row_id = cursor.get("rowId")
    sha = cursor.get("keySha256")
    if type(row_id) is not int or row_id <= 0 or not isinstance(sha, str) or not _SHA_RE.fullmatch(sha):
        raise ProtocolError(400, "bad_cursor")


def _check_window(window: Any, selector: str | None) -> dict[str, Any]:
    if not isinstance(window, dict):
        raise ProtocolError(400, "bad_window")
    if window.get("selector") != selector or not _is_uuid(window.get("replacementId")):
        raise ProtocolError(400, "bad_window")
    part, parts = window.get("part"), window.get("parts")
    if type(part) is not int or type(parts) is not int or not 1 <= part <= parts:
        raise ProtocolError(400, "bad_window")
    start, end = window.get("startInclusive"), window.get("endExclusive")
    if selector == "day":
        if not (_is_day(start) and _is_day(end)) or not start < end:
            raise ProtocolError(400, "bad_window")
    elif type(start) is not int or type(end) is not int or not start < end:
        raise ProtocolError(400, "bad_window")
    return {
        "replacementId": window["replacementId"],
        "selector": selector,
        "startInclusive": start,
        "endExclusive": end,
        "part": part,
        "parts": parts,
    }


def _is_day(value: Any) -> bool:
    if not isinstance(value, str) or not _DAY_RE.fullmatch(value):
        return False
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _check_type(value: Any, spec: str, *, nullable_ok: bool) -> None:
    nullable = spec.endswith("?") and nullable_ok
    kind = spec.rstrip("?")
    if value is None:
        if nullable:
            return
        raise ProtocolError(422, "invalid_record")
    ok = {
        "int": type(value) is int,
        "num": type(value) in (int, float) and math.isfinite(value),
        "str": isinstance(value, str),
        "bool": type(value) is bool,
        "day": _is_day(value),
    }[kind]
    if not ok:
        raise ProtocolError(422, "invalid_record")
