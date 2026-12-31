"""Loads the regulation into pgvector. Run by the Job: ``python -m rag_api.load [--force]``."""

import argparse

import psycopg

from rag_api.runtime import corpus_chunks, make_store


def load(store, chunks, force: bool = False) -> int:
    """Return how many chunks were written; 0 when the table is already complete.

    ``Store.ingest`` drops and recreates the table, which would break questions in flight,
    so a repeated Job must not do it without being told to.
    """
    try:
        existing = store.count()
    except psycopg.errors.UndefinedTable:
        existing = 0
    if existing == len(chunks) and not force:
        return 0
    return store.ingest(chunks)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--force", action="store_true", help="rebuild the table even if it is complete")
    args = parser.parse_args()
    chunks = corpus_chunks()
    written = load(make_store(), chunks, args.force)
    print(f"loaded {written} chunks" if written else f"already loaded: {len(chunks)} chunks, nothing to do")


if __name__ == "__main__":
    main()
