"""``POST /ask`` plus the two health checks Kubernetes needs."""

import logging
import os
import socket
from contextlib import asynccontextmanager

from aprag.agent import build_agent, summarize_run
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from rag_api.runtime import make_model, make_store

log = logging.getLogger("uvicorn.error")


class Question(BaseModel):
    question: str = Field(min_length=3, max_length=500)


class Answer(BaseModel):
    answer: str
    citations: list[str]
    abstained: bool
    retrieved: list[str]
    llm: str
    cost_brl: float
    version: str
    pod: str


def create_app(store=None, llm=None) -> FastAPI:
    version = os.getenv("APP_VERSION", "dev")
    parts = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Runs before the port opens. Loading the embedding model here means the first
        # question does not pay for it, and a Pod that cannot load it never gets traffic.
        parts["store"] = store or make_store()
        _ = parts["store"].embeddings
        parts["llm"] = llm or make_model()
        parts["agent"] = build_agent(parts["store"], parts["llm"], k=int(os.getenv("RAG_TOP_K", "5")))
        yield

    app = FastAPI(title="air-passenger-rights-rag", version=version, lifespan=lifespan)

    @app.get("/healthz")
    def healthz():
        """Liveness: the process answers. It ignores the database on purpose, because
        restarting the API does not fix a database that is down."""
        return {"status": "alive"}

    @app.get("/readyz")
    def readyz():
        """Readiness: the regulation is loaded and can be searched."""
        try:
            chunks = parts["store"].count()
            if chunks:
                _ = parts["store"].vectorstore  # opened once here, not by the first question
        except Exception as exc:
            log.warning("not ready: %s", type(exc).__name__)
            raise HTTPException(503, "database unavailable or regulation not loaded") from exc
        if not chunks:
            raise HTTPException(503, "regulation not loaded")
        return {"status": "ready", "chunks": chunks}

    @app.post("/ask")
    def ask(body: Question) -> Answer:
        run = summarize_run(parts["agent"].invoke({"question": body.question}))
        return Answer(**run, llm=parts["llm"].model, version=version, pod=socket.gethostname())

    return app
