"""Builds the agent's parts from environment variables (ConfigMap, Secret and image)."""

import os
from pathlib import Path

from aprag.corpus import Chunk, build_chunks, load_paragraphs
from aprag.llm import LLM, make_llm
from aprag.store import Store
from langchain_postgres import PGEngine

from rag_api.fake_llm import FakeLLM


def make_store() -> Store:
    store = Store()
    # The default pool hands out connections that died with a restarted database. pre_ping tests
    # each one first, so the API recovers by itself when the postgres Pod is replaced.
    store.engine = PGEngine.from_connection_string(url=store.url, pool_pre_ping=True)
    return store


def make_model() -> LLM:
    if os.getenv("APRAG_LLM_BACKEND", "fake") == "fake":
        return FakeLLM()
    return make_llm()


def corpus_chunks() -> list[Chunk]:
    # An installed aprag has no data/ folder next to it, so the path is explicit.
    return build_chunks(load_paragraphs(Path(os.environ["CORPUS_PATH"])))
