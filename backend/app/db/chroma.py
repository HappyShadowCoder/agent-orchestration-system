from functools import lru_cache
from typing import Any

import chromadb
from chromadb.api import ClientAPI
from chromadb.api.models.Collection import Collection

from app.config import get_settings
from app.llm import get_embeddings

GUIDELINES_COLLECTION = "coding_guidelines"
EPISODIC_COLLECTION = "episodic_memory"

# Default rules seeded on first run so the Performance & Style Agent has immediate context
DEFAULT_GUIDELINES = [
    {
        "id": "rule-sql-param",
        "text": "Always use parameterized queries or ORM bindings instead of string formatting/f-strings in SQL statements to prevent SQL injection.",
        "category": "security",
    },
    {
        "id": "rule-n-plus-one",
        "text": "Avoid N+1 database queries inside loops; use eager loading (joinedload/selectinload) or batch queries instead.",
        "category": "performance",
    },
    {
        "id": "rule-async-io",
        "text": "Do not call blocking synchronous I/O (requests.get, time.sleep) inside async FastAPI endpoints; use httpx.AsyncClient or asyncio.sleep.",
        "category": "performance",
    },
    {
        "id": "rule-secrets",
        "text": "Never hardcode API keys, passwords, JWT secrets, or tokens in source files; load them via pydantic-settings from environment variables.",
        "category": "security",
    },
    {
        "id": "rule-typing-docstrings",
        "text": "All public functions and FastAPI route handlers must include Python type annotations and a concise docstring.",
        "category": "style",
    },
]


@lru_cache
def get_chroma_client() -> ClientAPI:
    """Connect to the ChromaDB HTTP server running in Docker (default localhost:8001)."""
    settings = get_settings()
    return chromadb.HttpClient(host=settings.chroma_host, port=settings.chroma_port)


def _get_collection(name: str) -> Collection:
    client = get_chroma_client()
    return client.get_or_create_collection(name=name)


def seed_default_guidelines() -> int:
    """Idempotently populate coding_guidelines using our configured OpenAI embeddings.

    We embed explicitly via get_embeddings() so Chroma uses the exact EMBEDDING_MODEL
    from .env instead of downloading a local default model.
    """
    collection = _get_collection(GUIDELINES_COLLECTION)
    if collection.count() > 0:
        return collection.count()

    embeddings = get_embeddings()
    texts = [g["text"] for g in DEFAULT_GUIDELINES]
    vectors = embeddings.embed_documents(texts)

    collection.upsert(
        ids=[g["id"] for g in DEFAULT_GUIDELINES],
        documents=texts,
        embeddings=vectors,
        metadatas=[{"category": g["category"]} for g in DEFAULT_GUIDELINES],
    )
    return len(DEFAULT_GUIDELINES)


def query_guidelines(query: str, k: int = 3) -> list[dict[str, Any]]:
    """Retrieve the top-k most relevant coding guidelines for a given PR diff."""
    collection = _get_collection(GUIDELINES_COLLECTION)
    if collection.count() == 0:
        return []

    query_vector = get_embeddings().embed_query(query)
    results = collection.query(
        query_embeddings=[query_vector],
        n_results=min(k, collection.count()),
    )

    docs = results.get("documents", [[]])[0]
    metas = results.get("metadatas", [[]])[0]
    dists = results.get("distances", [[]])[0]

    return [
        {"text": doc, "metadata": meta or {}, "distance": dist}
        for doc, meta, dist in zip(docs, metas, dists)
    ]


def store_episodic_memory(
    thread_id: str,
    summary: str,
    metadata: dict[str, Any] | None = None,
    doc_id: str | None = None,
) -> str:
    """Persist a completed PR review, HITL decision, or false-positive correction."""
    collection = _get_collection(EPISODIC_COLLECTION)
    vector = get_embeddings().embed_query(summary)
    target_id = doc_id or f"run-{thread_id}"
    collection.upsert(
        ids=[target_id],
        documents=[summary],
        embeddings=[vector],
        metadatas=[metadata or {"thread_id": thread_id}],
    )
    return target_id


def delete_episodic_memory(doc_id: str) -> None:
    """Delete an episodic memory document by ID (e.g., when undoing a false-positive dismissal)."""
    collection = _get_collection(EPISODIC_COLLECTION)
    if collection.count() == 0:
        return
    collection.delete(ids=[doc_id])


def list_guidelines() -> list[dict[str, Any]]:
    """Return all stored coding guideline documents for the Memory Explorer UI."""
    collection = _get_collection(GUIDELINES_COLLECTION)
    if collection.count() == 0:
        return []
    data = collection.get(include=["documents", "metadatas"])
    return [
        {"id": doc_id, "text": doc, "metadata": meta or {}}
        for doc_id, doc, meta in zip(
            data.get("ids", []),
            data.get("documents", []),
            data.get("metadatas", []),
        )
    ]


def add_guideline(doc_id: str, text: str, category: str = "style") -> dict[str, Any]:
    """Embed and upsert a custom repository coding guideline into ChromaDB."""
    collection = _get_collection(GUIDELINES_COLLECTION)
    vector = get_embeddings().embed_query(text)
    metadata = {"category": category}
    collection.upsert(
        ids=[doc_id],
        documents=[text],
        embeddings=[vector],
        metadatas=[metadata],
    )
    return {"id": doc_id, "text": text, "metadata": metadata}


def delete_guideline(doc_id: str) -> None:
    """Delete a coding guideline by ID."""
    collection = _get_collection(GUIDELINES_COLLECTION)
    collection.delete(ids=[doc_id])


def list_episodic_memories(limit: int = 50) -> list[dict[str, Any]]:
    """Return stored episodic PR review memories."""
    collection = _get_collection(EPISODIC_COLLECTION)
    if collection.count() == 0:
        return []
    data = collection.get(limit=limit, include=["documents", "metadatas"])
    return [
        {"id": doc_id, "text": doc, "metadata": meta or {}}
        for doc_id, doc, meta in zip(
            data.get("ids", []),
            data.get("documents", []),
            data.get("metadatas", []),
        )
    ]


def query_episodic_memory(query: str, k: int = 3) -> list[dict[str, Any]]:
    """Recall past PR review summaries and human escalation decisions similar to this diff."""
    collection = _get_collection(EPISODIC_COLLECTION)
    if collection.count() == 0:
        return []

    query_vector = get_embeddings().embed_query(query)
    results = collection.query(
        query_embeddings=[query_vector],
        n_results=min(k, collection.count()),
    )

    docs = results.get("documents", [[]])[0]
    metas = results.get("metadatas", [[]])[0]
    return [{"text": doc, "metadata": meta or {}} for doc, meta in zip(docs, metas)]
