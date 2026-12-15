"""HTTP endpoint NOOP pushes to: GET for capabilities, POST for one NDJSON batch."""

from __future__ import annotations

import hmac
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers.http import KEY_HASS

from .const import API_PATH, DOMAIN, MAX_WIRE_BYTES
from .protocol import ProtocolError, capabilities, decode_body, error_body, negotiate, parse_batch

if TYPE_CHECKING:
    from . import NoopRuntime

_LOGGER = logging.getLogger(__name__)
ACCEPT_VERSION_HEADER = "NOOP-Push-Accept-Version"


class NoopPushView(HomeAssistantView):
    """Receiver endpoint. Home Assistant login is not used; NOOP's own bearer token is checked."""

    url = API_PATH
    name = "api:noop_push"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        runtime, failure = _authorise(request)
        if failure is not None:
            return failure
        try:
            negotiate(request.headers.get(ACCEPT_VERSION_HEADER))
        except ProtocolError as err:
            return _error(err)
        return web.json_response(capabilities(runtime.receiver.receiver_state_id, runtime.streams))

    async def post(self, request: web.Request) -> web.Response:
        runtime, failure = _authorise(request)
        if failure is not None:
            return failure
        try:
            if request.content_length is not None and request.content_length > MAX_WIRE_BYTES:
                raise ProtocolError(413, "body_too_large")
            raw = await _read_bounded(request)
            body = decode_body(raw, request.headers.get("Content-Encoding"))
            batch = parse_batch(body, runtime.streams)
            ack = await runtime.receiver.handle(batch)
        except ProtocolError as err:
            _LOGGER.debug("Refused NOOP push batch: %s (%s)", err.code, err.status)
            return _error(err)
        return web.json_response(ack)


def _authorise(request: web.Request) -> tuple[Any, web.Response | None]:
    runtime: NoopRuntime | None = request.app[KEY_HASS].data.get(DOMAIN, {}).get("runtime")
    if runtime is None:
        return None, _error(ProtocolError(404, "not_configured"))
    header = request.headers.get("Authorization", "")
    supplied = header[7:] if header.startswith("Bearer ") else ""
    if not supplied or not hmac.compare_digest(supplied.encode(), runtime.token.encode()):
        return None, _error(ProtocolError(401, "unauthorized"))
    return runtime, None


async def _read_bounded(request: web.Request) -> bytes:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.content.iter_chunked(64 * 1024):
        total += len(chunk)
        if total > MAX_WIRE_BYTES:
            raise ProtocolError(413, "body_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


def _error(err: ProtocolError) -> web.Response:
    return web.json_response(error_body(err.code), status=err.status)
