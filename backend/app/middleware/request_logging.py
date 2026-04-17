import time
import logging
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

logger = logging.getLogger("datatalk.requests")


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        path = request.url.path
        method = request.method

        try:
            response = await call_next(request)
            elapsed = (time.perf_counter() - start) * 1000
            logger.info("%s %s %d %.1fms", method, path, response.status_code, elapsed)
            return response
        except Exception as e:
            elapsed = (time.perf_counter() - start) * 1000
            logger.error("%s %s failed %.1fms: %s", method, path, elapsed, str(e))
            raise
