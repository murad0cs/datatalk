import asyncio
import logging
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

logger = logging.getLogger("datatalk.concurrency")


class ConcurrencyLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, limit: int = 20, acquire_timeout: float = 2.0):
        super().__init__(app)
        self.semaphore = asyncio.Semaphore(limit)
        self.acquire_timeout = acquire_timeout

    async def dispatch(self, request: Request, call_next):
        try:
            await asyncio.wait_for(self.semaphore.acquire(), timeout=self.acquire_timeout)
        except asyncio.TimeoutError:
            logger.warning("Concurrency limit reached: %s %s", request.method, request.url.path)
            return JSONResponse({"detail": "Server busy, try again shortly"}, status_code=503)

        try:
            return await call_next(request)
        finally:
            self.semaphore.release()
