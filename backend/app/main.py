import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse
from app.database import db
from app.agent import orchestrator
from app.agent.stream import chat_stream
from app.agent.conversation import conversation_manager
from app.agent.cache import response_cache
from app.agent.memory import agent_memory
from app.config import get_settings
from app.middleware.request_logging import RequestLoggingMiddleware
from app.middleware.timeout import RequestTimeoutMiddleware
from app.middleware.concurrency import ConcurrencyLimitMiddleware

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    provider = settings.resolve_provider()
    if provider == "none":
        logger.error("No LLM API key found. Add one to .env")
    else:
        logger.info("LLM provider: %s (auto-detected)" if settings.llm_provider == "auto" else "LLM provider: %s", provider)
    db.connect()
    yield
    db.close()


app = FastAPI(title="DataTalk API", lifespan=lifespan)

# middleware applied bottom-to-top: timeout → concurrency → logging → CORS
app.add_middleware(RequestTimeoutMiddleware, timeout=60.0)
app.add_middleware(ConcurrencyLimitMiddleware, limit=20, acquire_timeout=2.0)
app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    fields = [f"{e['loc'][-1]}: {e['msg']}" for e in exc.errors()]
    return JSONResponse({"success": False, "message": "Validation failed", "fields": fields}, status_code=400)


@app.middleware("http")
async def handle_disconnections(request: Request, call_next):
    try:
        return await call_next(request)
    except RuntimeError:
        if await request.is_disconnected():
            logger.info("Client disconnected: %s", request.url.path)
            return JSONResponse({"detail": "Client disconnected"}, status_code=499)
        raise


class ChatRequest(BaseModel):
    message: str
    conversationId: str | None = None
    # Eval-only: swap the system prompt to measure the delta from the production
    # prompt. Never set by the frontend; used by backend/eval/run.py --baseline.
    systemPromptOverride: str | None = None


@app.post("/api/chat")
def chat(req: ChatRequest):
    if not req.message.strip():
        raise HTTPException(400, "Message cannot be empty.")
    try:
        return orchestrator.chat(req.message, req.conversationId, req.systemPromptOverride)
    except Exception as e:
        logger.exception("Chat failed")
        raise HTTPException(500, "Something went wrong. Please try again.")


@app.post("/api/chat/stream")
def chat_sse(req: ChatRequest):
    if not req.message.strip():
        raise HTTPException(400, "Message cannot be empty.")
    return EventSourceResponse(chat_stream(req.message, req.conversationId, req.systemPromptOverride))


@app.get("/api/conversations")
def list_conversations():
    return conversation_manager.list_all()


@app.get("/api/conversations/{cid}/history")
def get_history(cid: str):
    return conversation_manager.get_history(cid)


@app.delete("/api/cache")
def clear_cache():
    response_cache.clear()
    return {"cleared": True}


@app.get("/api/memory")
def get_memory():
    return agent_memory.list_all()


@app.delete("/api/memory")
def clear_memory():
    """Clear learned corrections. Used by the eval harness to isolate runs."""
    agent_memory.clear()
    return {"cleared": True}


@app.get("/api/health")
def health():
    return {"status": "ok"}
