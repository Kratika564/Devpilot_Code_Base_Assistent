from collections.abc import Sequence
from dataclasses import dataclass
import math
import os
from pathlib import Path
import time
from typing import Any
import uuid

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import database  # noqa: F401 - ensures environment variables are loaded
from models import EMBEDDING_DIMENSION, CodeChunk, File
from services.indexing_service import is_ignored_file

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


def _resolve_embedding_model() -> str:
    explicit = os.getenv("OPENAI_EMBEDDING_MODEL", "").strip()
    if explicit:
        return explicit
    if not os.getenv("OPENAI_API_KEY", "").strip() and os.getenv("GEMINI_API_KEY", "").strip():
        return "gemini-embedding-001"
    return "text-embedding-3-small"


OPENAI_EMBEDDING_MODEL = _resolve_embedding_model()
EMBEDDING_BATCH_SIZE = int(os.getenv("EMBEDDING_BATCH_SIZE", "64"))
if EMBEDDING_BATCH_SIZE <= 0:
    raise RuntimeError("EMBEDDING_BATCH_SIZE must be a positive integer")

EMBEDDING_MAX_RETRIES = int(os.getenv("EMBEDDING_MAX_RETRIES", "3"))
if EMBEDDING_MAX_RETRIES < 0:
    raise RuntimeError("EMBEDDING_MAX_RETRIES must be non-negative")

EMBEDDING_RETRY_BASE_SECONDS = float(
    os.getenv("EMBEDDING_RETRY_BASE_SECONDS", "1.0")
)
if EMBEDDING_RETRY_BASE_SECONDS <= 0:
    raise RuntimeError("EMBEDDING_RETRY_BASE_SECONDS must be positive")

OPENAI_TIMEOUT_SECONDS = float(os.getenv("OPENAI_TIMEOUT_SECONDS", "30.0"))
if OPENAI_TIMEOUT_SECONDS <= 0:
    raise RuntimeError("OPENAI_TIMEOUT_SECONDS must be positive")


class EmbeddingError(RuntimeError):
    """Raised when embedding generation fails."""


class EmbeddingRateLimitError(EmbeddingError):
    """Raised when OpenAI embedding rate limits persist after retries."""


class EmbeddingDimensionError(EmbeddingError):
    """Raised when an embedding vector does not match the configured column dimension."""


@dataclass(frozen=True)
class EmbeddingSyncResult:
    chunks_embedded: int
    chunks_unchanged: int
    total_chunks: int


def _get_openai_client() -> OpenAI:
    openai_key = os.getenv("OPENAI_API_KEY", "").strip()
    if openai_key:
        base_url = os.getenv("OPENAI_BASE_URL", "").strip() or None
        return OpenAI(
            api_key=openai_key,
            base_url=base_url,
            timeout=OPENAI_TIMEOUT_SECONDS,
            max_retries=0,
        )

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if gemini_key:
        base_url = os.getenv("OPENAI_BASE_URL", "").strip() or GEMINI_OPENAI_BASE_URL
        return OpenAI(
            api_key=gemini_key,
            base_url=base_url,
            timeout=OPENAI_TIMEOUT_SECONDS,
            max_retries=0,
        )

    raise EmbeddingError("OPENAI_API_KEY or GEMINI_API_KEY environment variable is not set")


def _validate_embedding_vector(vector: Sequence[float]) -> list[float]:
    if len(vector) != EMBEDDING_DIMENSION:
        raise EmbeddingDimensionError(
            f"Expected embedding dimension {EMBEDDING_DIMENSION}, got {len(vector)}"
        )
    validated: list[float] = []
    for value in vector:
        num = float(value)
        if not math.isfinite(num):
            raise EmbeddingError("Embedding vector contains non-finite value")
        validated.append(num)
    return validated


def _request_embedding_batch(
    client: Any,
    batch: list[str],
    max_retries: int,
    retry_base_seconds: float,
) -> list[list[float]]:
    for attempt in range(max_retries + 1):
        try:
            kwargs: dict[str, Any] = {
                "model": OPENAI_EMBEDDING_MODEL,
                "input": batch,
            }
            if isinstance(client, OpenAI) and OPENAI_EMBEDDING_MODEL.startswith("gemini-"):
                kwargs["dimensions"] = EMBEDDING_DIMENSION
            response = client.embeddings.create(**kwargs)
            items = [
                item
                for _, item in sorted(
                    enumerate(response.data),
                    key=lambda pair: (
                        pair[1].index
                        if getattr(pair[1], "index", None) is not None
                        else pair[0]
                    ),
                )
            ]
            if len(items) != len(batch):
                raise EmbeddingError(
                    f"Expected {len(batch)} embeddings, received {len(items)}"
                )
            return [_validate_embedding_vector(item.embedding) for item in items]
        except EmbeddingError:
            raise
        except RateLimitError as exc:
            error_text = str(exc).lower()
            is_quota_exhausted = (
                getattr(exc, "code", None) == "insufficient_quota"
                or "insufficient_quota" in error_text
                or "no credits remaining" in error_text
            )
            if is_quota_exhausted or attempt >= max_retries:
                raise EmbeddingRateLimitError(
                    "OpenAI embedding rate limit or quota exceeded. Please check billing or try again later."
                ) from exc
            time.sleep(retry_base_seconds * (2**attempt))
        except (APITimeoutError, APIConnectionError) as exc:
            if attempt >= max_retries:
                raise EmbeddingError(
                    "OpenAI embedding service is currently unreachable or timed out"
                ) from exc
            time.sleep(retry_base_seconds * (2**attempt))
        except APIStatusError as exc:
            if exc.status_code in {429, 500, 502, 503, 504} and attempt < max_retries:
                time.sleep(retry_base_seconds * (2**attempt))
                continue
            raise EmbeddingError(
                f"OpenAI embedding API returned status {exc.status_code}"
            ) from exc
        except Exception as exc:
            raise EmbeddingError("Unexpected error during embedding generation") from exc

    raise EmbeddingError("Failed to generate embeddings after retries")


def generate_embeddings(
    texts: Sequence[str],
    batch_size: int = EMBEDDING_BATCH_SIZE,
    client: Any = None,
    max_retries: int = EMBEDDING_MAX_RETRIES,
    retry_base_seconds: float = EMBEDDING_RETRY_BASE_SECONDS,
) -> list[list[float]]:
    """Generate validated embeddings for a sequence of texts in batches."""
    if batch_size <= 0:
        raise ValueError("batch_size must be a positive integer")
    if not texts:
        return []
    if any(not text or not text.strip() for text in texts):
        raise ValueError("Cannot generate embeddings for empty text")

    openai_client = client or _get_openai_client()
    all_embeddings: list[list[float]] = []

    for start in range(0, len(texts), batch_size):
        batch = list(texts[start : start + batch_size])
        all_embeddings.extend(
            _request_embedding_batch(
                openai_client,
                batch,
                max_retries=max_retries,
                retry_base_seconds=retry_base_seconds,
            )
        )

    return all_embeddings


def embed_query(question: str, client: Any = None) -> list[float]:
    """Convert a user question into an embedding vector using the same model."""
    cleaned = question.strip()
    if not cleaned:
        raise ValueError("Query text cannot be empty")
    return generate_embeddings([cleaned], batch_size=1, client=client)[0]


def embed_repository_chunks(
    repository_id: uuid.UUID,
    db: Session,
    batch_size: int = EMBEDDING_BATCH_SIZE,
    client: Any = None,
) -> EmbeddingSyncResult:
    """Generate and store embeddings in batches only for chunks without embeddings."""
    if batch_size <= 0:
        raise ValueError("batch_size must be a positive integer")

    total_chunks = (
        db.scalar(
            select(func.count(CodeChunk.id)).where(
                CodeChunk.repository_id == repository_id
            )
        )
        or 0
    )

    rows = db.execute(
        select(CodeChunk, File.file_path)
        .join(File, CodeChunk.file_id == File.id)
        .where(
            CodeChunk.repository_id == repository_id,
            CodeChunk.embedding.is_(None),
        )
        .order_by(File.file_path, CodeChunk.start_line, CodeChunk.id)
    ).all()

    pending_items: list[tuple[CodeChunk, str]] = []
    for chunk, file_path in rows:
        # Defense-in-depth: never send secrets or ignored files to the embedding API.
        if is_ignored_file(Path(file_path)) or not chunk.content.strip():
            continue
        pending_items.append((chunk, f"File: {file_path}\n{chunk.content}"))

    if not pending_items:
        return EmbeddingSyncResult(
            chunks_embedded=0,
            chunks_unchanged=total_chunks,
            total_chunks=total_chunks,
        )

    openai_client = client or _get_openai_client()
    chunks_embedded = 0

    for start in range(0, len(pending_items), batch_size):
        batch_items = pending_items[start : start + batch_size]
        batch_texts = [text for _chunk, text in batch_items]
        vectors = generate_embeddings(
            batch_texts,
            batch_size=batch_size,
            client=openai_client,
        )
        for (chunk, _text), vector in zip(batch_items, vectors, strict=True):
            chunk.embedding = _validate_embedding_vector(vector)
        db.commit()
        chunks_embedded += len(batch_items)

    return EmbeddingSyncResult(
        chunks_embedded=chunks_embedded,
        chunks_unchanged=max(0, total_chunks - chunks_embedded),
        total_chunks=total_chunks,
    )
