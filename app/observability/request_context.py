from __future__ import annotations

from contextvars import ContextVar
from uuid import uuid4

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


REQUEST_ID_HEADER = "X-Request-Id"

_request_id_var: ContextVar[str | None] = ContextVar("nocturne_request_id", default=None)


class RequestContext:
    """Static accessor for the ambient per-request id.

    Thin wrapper around a :class:`ContextVar` so downstream code (activity
    logging, structured logs) can discover the current ``X-Request-Id`` without
    threading it through every call site. Lifespan is set/reset by
    :class:`RequestIdMiddleware`.
    """

    @staticmethod
    def current_request_id() -> str | None:
        """Return the request id bound to the current context, or ``None``."""
        return _request_id_var.get()

    @staticmethod
    def set_request_id(request_id: str) -> None:
        """Bind ``request_id`` as the ambient id for the current context."""
        _request_id_var.set(request_id)

    @staticmethod
    def new_request_id() -> str:
        """Generate a fresh random UUID4 request id."""
        return str(uuid4())


class RequestIdMiddleware(BaseHTTPMiddleware):
    """Starlette middleware that guarantees every request carries an id.

    On the way in: reads the ``X-Request-Id`` header if the client supplied a
    non-blank value, otherwise mints a fresh UUID4. Binds the id into the
    per-request :class:`ContextVar` for the duration of the handler. On the
    way out: echoes the id back on the response under the same header so
    clients and log aggregators can correlate across hops.
    """

    async def dispatch(self, request: Request, call_next) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER)
        request_id = incoming.strip() if incoming and incoming.strip() else RequestContext.new_request_id()
        token = _request_id_var.set(request_id)
        try:
            response = await call_next(request)
        finally:
            _request_id_var.reset(token)
        response.headers[REQUEST_ID_HEADER] = request_id
        return response
