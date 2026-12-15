"""Wire-format rules, independent of Home Assistant."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from custom_components.noop_push.const import ADVERTISED_STREAMS, MAX_DECODED_BYTES
from custom_components.noop_push.journal import build_payload, derive_key, norm_question, notify_data, sign
from custom_components.noop_push.protocol import ProtocolError, decode_body, negotiate, parse_batch

FIXTURES = Path(__file__).parent / "fixtures"
STREAMS = set(ADVERTISED_STREAMS)


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.ndjson").read_bytes()


def test_every_fixture_from_noops_encoder_parses_and_acks_exactly() -> None:
    for path in sorted(FIXTURES.glob("*.ndjson")):
        batch = parse_batch(path.read_bytes(), STREAMS | {"journal"})
        expected = json.loads((FIXTURES / f"{path.stem}.expected_ack.json").read_text())
        assert batch.ack() == expected, path.name


def test_window_and_cursor_fields() -> None:
    daily = parse_batch(fixture("01_daily_noop"), STREAMS)
    assert daily.window["selector"] == "day"
    assert daily.window["startInclusive"] == "2026-12-02"
    assert daily.window["endExclusive"] == "2026-12-16"
    assert [r["key"]["day"] for r in daily.records] == ["2026-12-13", "2026-12-14", "2026-12-15"]
    battery = parse_batch(fixture("07_battery_b"), STREAMS)
    assert battery.start_cursor["rowId"] < battery.end_cursor["rowId"]


def test_gzip_and_identity_decode_to_the_same_body() -> None:
    body = fixture("03_journal")
    assert decode_body(gzip.compress(body), "gzip") == body
    assert decode_body(body, None) == body
    # The web server may already have undone the coding even though the header still says gzip.
    assert decode_body(body, "gzip") == body
    with pytest.raises(ProtocolError) as err:
        decode_body(body, "br")
    assert err.value.status == 415


def test_gzip_bomb_is_refused() -> None:
    bomb = gzip.compress(b"{" + b" " * (MAX_DECODED_BYTES + 10))
    with pytest.raises(ProtocolError) as err:
        decode_body(bomb, "gzip")
    assert err.value.status == 413


def test_version_negotiation() -> None:
    assert negotiate("1.0") == "1.0"
    assert negotiate("2.0, 1.0") == "1.0"
    assert negotiate(None) == "1.0"
    with pytest.raises(ProtocolError) as err:
        negotiate("2.0")
    assert err.value.status == 406


@pytest.mark.parametrize(
    ("mutate", "status", "code"),
    [
        (lambda h, r: (h.update(protocolVersion="2.0"), r), 422, "unsupported_version"),
        (lambda h, r: (h.update(stream="hrSample"), r), 422, "stream_not_accepted"),
        (lambda h, r: (h.update(stream="nope"), r), 422, "unknown_stream"),
        (lambda h, r: (h.update(batchId="NOT-A-UUID"), r), 400, "bad_header"),
        (lambda h, r: (h.update(recordCount=99), r), 400, "record_count_mismatch"),
        (lambda h, r: (h.update(delivery="append"), r), 422, "wrong_delivery"),
        (lambda h, r: (h["window"].update(selector="startTs"), r), 400, "bad_window"),
        (lambda h, r: (h["window"].update(part=2), r), 400, "bad_window"),
        (lambda h, r: (r[0]["key"].update(day="2025-01-01"), r), 422, "record_outside_window"),
        (lambda h, r: (r[0]["data"].pop("answeredYes"), r), 422, "invalid_record"),
        (lambda h, r: (r[0]["data"].update(answeredYes="yes"), r), 422, "invalid_record"),
        (lambda h, r: (r[0]["key"].update(extra=1), r), 422, "invalid_record"),
        (lambda h, r: (r.append(r[0]), h.update(recordCount=len(r))), 400, "duplicate_key"),
    ],
)
def test_malformed_batches_are_refused(mutate, status: int, code: str) -> None:
    lines = fixture("03_journal").decode().splitlines()
    header = json.loads(lines[0])
    records = [json.loads(line) for line in lines[1:]]
    mutate(header, records)
    body = "\n".join(json.dumps(x, separators=(",", ":")) for x in [header, *records]) + "\n"
    with pytest.raises(ProtocolError) as err:
        parse_batch(body.encode(), STREAMS)
    assert (err.value.status, err.value.code) == (status, code)


def test_framing_rules() -> None:
    body = fixture("03_journal")
    for bad in (body[:-1], body + b"\n", b"\xef\xbb\xbf" + body, body.replace(b"true", b"NaN", 1)):
        with pytest.raises(ProtocolError):
            parse_batch(bad, STREAMS)


def test_unknown_data_members_are_kept() -> None:
    lines = fixture("03_journal").decode().splitlines()
    record = json.loads(lines[1])
    record["data"]["futureField"] = 1
    body = "\n".join([lines[0], json.dumps(record), *lines[2:]]) + "\n"
    batch = parse_batch(body.encode(), STREAMS)
    assert batch.records[0]["data"]["futureField"] == 1


def test_journal_signature_matches_the_noop_fork_vector() -> None:
    """Same three values as JournalIntentProtocolTest in the NOOP fork."""
    token = "test-token-0123456789abcdef"
    key = derive_key(token)
    assert key.hex() == "a4de55dd2d64fb668717d6ebc499164a492c5f8496bd6b2e602e828b621c0363"
    payload = build_payload(op="set", day="2026-12-15", question="Did you use a sauna?", yes=True, ts_ms=1765800000000)
    assert payload == '{"v":1,"op":"set","day":"2026-12-15","question":"Did you use a sauna?","yes":true,"ts":1765800000000}'
    assert sign(key, payload) == "527d497d873f5900ce4833778679f48587d851313b59fc0224385c58d6369eaa"


def test_notify_extras_survive_the_companion_apps_parser() -> None:
    """Re-implements the companion app's addExtrasToIntent split to prove nothing is mangled."""
    from urllib.parse import unquote_plus

    payload = build_payload(
        op="set", day="2026-12-15", question="Did you, really: use a sauna?", yes=True, ts_ms=1,
        notes="20 min, 90°C: hot + dry", include_notes=True,
    )
    data = notify_data("com.noop.whoop.staging", payload, "0123456789" * 6 + "abcd")
    extras = {}
    for item in data["intent_extras"].split(","):
        chunks = item.split(":")
        name, kind = chunks[0], chunks[-1]
        value = ":".join(chunks[1:-1])
        extras[name] = unquote_plus(value) if kind == "urlencoded" else value
    assert extras["payload"] == payload
    assert extras["sig"] == "0123456789" * 6 + "abcd"


def test_question_identity() -> None:
    assert norm_question("  Did you use a   SAUNA? ") == "did you use a sauna?"


def test_water_payload_and_ounces() -> None:
    from custom_components.noop_push.journal import build_water_payload, to_ml
    assert to_ml(8, "oz") == 237 and to_ml(-8, "oz") == -237 and to_ml(500, "ml") == 500
    assert build_water_payload(day="2026-12-15", ml=237, entry_id="abcdefgh-1", ts_ms=5) == (
        '{"v":1,"op":"water","day":"2026-12-15","ml":237,"id":"abcdefgh-1","ts":5}'
    )
