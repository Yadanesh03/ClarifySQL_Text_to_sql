"""The HTTP API. It only translates between HTTP and app.engine.session; no decisions are made here."""

import logging
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.benchmark_results import load_results
from app.config import ROOT
from app.engine.session import ClarificationClosed, NotFound, SessionError, Sessions
from app.engine.types import UserReply
from app.llm.errors import LlmError, LlmUnavailable, QuotaExhausted
from app.llm.fallback import create_live_client, quota_status

log = logging.getLogger(__name__)

FRONTEND = ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Check the models before the first question, so that a wrong name or key is not a surprise later."""
    app.state.sessions, app.state.problem = None, None
    try:
        client = create_live_client()
        app.state.sessions = Sessions(client)
        client.check_model()
    except LlmUnavailable as error:
        log.warning("%s The app starts anyway.", error)
    except LlmError as error:
        app.state.problem = str(error)
        log.error("%s", error)
    yield


app = FastAPI(title="Text-to-SQL assistant", lifespan=lifespan)
# Requests that reach this port under another host name come from a web page that tries to use the local API.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


def error_response(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"code": code, "message": message, **extra}, status)


class NotReady(Exception):
    pass


@app.exception_handler(NotReady)
def not_ready(request: Request, error: NotReady):
    return error_response(503, "not_configured", str(error))


@app.exception_handler(SessionError)
def session_error(request: Request, error: SessionError):
    status, code = {NotFound: (404, "not_found"), ClarificationClosed: (409, "clarification_closed")}.get(
        type(error), (422, "invalid"))
    return error_response(status, code, str(error))


@app.exception_handler(LlmError)
def llm_error(request: Request, error: LlmError):
    if isinstance(error, QuotaExhausted):
        return error_response(429, "quota_exhausted", str(error), resets_at=error.resets_at.isoformat())
    if isinstance(error, LlmUnavailable):
        return error_response(503, "llm_unavailable", str(error))
    log.error("%s", error)
    return error_response(502, "llm_refused", str(error))


@app.exception_handler(psycopg.OperationalError)
def database_error(request: Request, error: psycopg.OperationalError):
    log.error("database: %s", error)
    return error_response(503, "database_unavailable", "The database is not reachable. Start it with: docker compose up -d")


def get_sessions(request: Request) -> Sessions:
    if request.app.state.problem or request.app.state.sessions is None:
        raise NotReady(request.app.state.problem or "The app is still starting.")
    return request.app.state.sessions


SessionsDep = Annotated[Sessions, Depends(get_sessions)]


class NewQuestion(BaseModel):
    question: str = Field(max_length=1000)
    clarify: bool = True


@app.get("/api/status")
def status(sessions: SessionsDep) -> dict:
    return quota_status(sessions.client)


@app.post("/api/conversations", status_code=201)
def create_conversation(sessions: SessionsDep) -> dict:
    return {"id": str(sessions.create())}


@app.get("/api/conversations/{conversation_id}")
def read_conversation(conversation_id: UUID, sessions: SessionsDep) -> dict:
    return {"id": str(conversation_id), "turns": sessions.load(conversation_id)}


@app.post("/api/conversations/{conversation_id}/questions")
def ask(conversation_id: UUID, body: NewQuestion, sessions: SessionsDep) -> dict:
    return sessions.ask(conversation_id, body.question, body.clarify)


@app.post("/api/clarifications/{clarification_id}/reply")
def reply(clarification_id: UUID, body: UserReply, sessions: SessionsDep) -> dict:
    return sessions.reply(clarification_id, body)


@app.get("/api/benchmark")
def benchmark() -> dict:
    try:
        results = load_results()
    except ValidationError as error:
        log.error("results.json: %s", error)
        return error_response(500, "bad_results", "The saved benchmark results cannot be read.")
    return {"status": "done", "results": results} if results else {"status": "not_run"}


if FRONTEND.is_dir():
    # Built with `npm run build`; during development Vite serves the pages and forwards /api to this server.
    app.mount("/", StaticFiles(directory=FRONTEND, html=True))
