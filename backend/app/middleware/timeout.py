import asyncio
import logging
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger("datatalk.timeout")


class RequestTimeoutMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, timeout: float = 60.0):
        super().__init__(app)
        self.timeout = timeout

    async def dispatch(self, request: Request, call_next):
        try:
            return await asyncio.wait_for(call_next(request), timeout=self.timeout)
        except asyncio.TimeoutError:
            logger.warning("Request timeout: %s %s", request.method, request.url.path)
            return JSONResponse({"detail": "Request timed out"}, status_code=504)
