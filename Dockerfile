FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS deps
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first: this layer is rebuilt only when the lock file changes.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY README.md ./
COPY src ./src
RUN uv sync --locked --no-dev --no-editable --no-cache

# The embedding model ships inside the image, so a new Pod starts without calling Hugging Face.
FROM deps AS model
ENV FASTEMBED_CACHE_PATH=/models
RUN /app/.venv/bin/python -c "from aprag.embeddings import FastEmbedEmbeddings; FastEmbedEmbeddings('minilm')" \
    && chmod -R a+rX /models

FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
RUN useradd --uid 10001 --no-create-home app
WORKDIR /app
COPY --from=model /models /models
# The regulation comes from the agent's repository, same commit as the dependency, checked by hash.
# It goes into a folder that already exists: ADD applies --chmod to the folders it creates too.
ADD --chmod=444 --checksum=sha256:00ecc7dbcc7464956d38286389a32b44ea5c69abd8360d8914699536583b689e \
    https://raw.githubusercontent.com/gabrielbelcastro/air-passenger-rights-rag/5db7282de68985a686737192767b7f2e9fe10eee/data/res400_compilado.txt \
    /app/res400_compilado.txt
COPY --from=deps /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    APRAG_EMBED=minilm \
    FASTEMBED_CACHE_PATH=/models \
    HF_HUB_OFFLINE=1 \
    CORPUS_PATH=/app/res400_compilado.txt
USER 10001
EXPOSE 8000
CMD ["uvicorn", "--factory", "rag_api.main:create_app", "--host", "0.0.0.0", "--port", "8000"]
# Last on purpose: v1 and v2 share every layer above.
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION
