"""API behaviour with a fake store and the fake model (no network, no database)."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import psycopg
import pytest
from aprag.store import Hit
from fastapi.testclient import TestClient

from rag_api.fake_llm import FakeLLM
from rag_api.load import load
from rag_api.main import create_app

HIT = Hit(
    "art-14#1",
    "14",
    "Resolução ANAC nº 400/2016, Art. 14 | Bagagens\nArt. 14. Franquia mínima de 10 (dez) quilos.\n§ 1º ...",
    0.1,
)


class FakeStore:
    embeddings = vectorstore = None

    def __init__(self, count=74, hits=(HIT,), error=None):
        self._count, self.hits, self.error = count, list(hits), error
        self.ingested = 0

    def count(self):
        if self.error:
            raise self.error
        return self._count

    def search(self, question, k=5, mode="dense"):
        return self.hits[:k]

    def ingest(self, chunks):
        self.ingested += 1
        return len(chunks)


def client(store):
    return TestClient(create_app(store, FakeLLM(), corpus_size=74))


def test_ask_answers_with_the_article_that_was_retrieved(monkeypatch):
    monkeypatch.setenv("APP_VERSION", "v9")
    with client(FakeStore()) as c:
        body = c.post("/ask", json={"question": "Quantos quilos de bagagem de mão?"}).json()
    assert body["citations"] == ["Art. 14"]
    assert "10 (dez) quilos" in body["answer"]
    assert body["abstained"] is False
    assert (body["llm"], body["version"], body["cost_brl"]) == ("fake", "v9", 0)
    assert body["pod"]


def test_ask_abstains_when_nothing_is_retrieved():
    with client(FakeStore(hits=())) as c:
        body = c.post("/ask", json={"question": "Qual a capital da França?"}).json()
    assert body["abstained"] is True and body["citations"] == []


@pytest.mark.parametrize("payload", [{}, {"question": "a"}, {"question": "x" * 501}])
def test_ask_rejects_bad_input(payload):
    with client(FakeStore()) as c:
        assert c.post("/ask", json=payload).status_code == 422


@pytest.mark.parametrize(("count", "status"), [(74, 200), (73, 503), (0, 503)])
def test_ready_only_when_the_whole_regulation_is_loaded(count, status):
    with client(FakeStore(count)) as c:
        assert c.get("/readyz").status_code == status


def test_a_pile_of_slow_questions_does_not_look_like_a_hang():
    release, waiting = threading.Event(), []

    class Slow(FakeStore):
        def search(self, *args, **kwargs):
            waiting.append(1)
            release.wait(30)
            return super().search(*args, **kwargs)

    with client(Slow()) as c, ThreadPoolExecutor(50) as pool:
        for _ in range(45):  # FastAPI answers "def" routes with 40 threads
            pool.submit(c.post, "/ask", json={"question": "Quantos quilos?"})
        try:
            deadline = time.monotonic() + 20
            while len(waiting) < 40 and time.monotonic() < deadline:
                time.sleep(0.05)
            assert len(waiting) == 40
            assert pool.submit(c.get, "/healthz").result(timeout=5).status_code == 200
        finally:
            release.set()


def test_database_down_removes_the_pod_from_traffic_but_does_not_restart_it():
    with client(FakeStore(error=psycopg.OperationalError("refused"))) as c:
        assert c.get("/readyz").status_code == 503
        assert c.get("/healthz").status_code == 200


def test_a_model_that_does_not_load_stops_the_start():
    class Broken(FakeStore):
        @property
        def embeddings(self):
            raise ValueError("no such model")

    with pytest.raises(ValueError), client(Broken()):
        pass


def test_load_skips_a_complete_table_and_fills_a_missing_or_partial_one():
    chunks = [SimpleNamespace()] * 74
    complete, partial = FakeStore(74), FakeStore(10)
    missing = FakeStore(error=psycopg.errors.UndefinedTable("no table"))
    assert load(complete, chunks) == 0 and complete.ingested == 0
    assert load(complete, chunks, force=True) == 74
    assert load(partial, chunks) == 74
    assert load(missing, chunks) == 74


def test_load_does_not_hide_a_database_error():
    with pytest.raises(psycopg.OperationalError):
        load(FakeStore(error=psycopg.OperationalError("refused")), [1])
