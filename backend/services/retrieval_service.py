from dataclasses import dataclass
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from models import CodeChunk, File
from services.embedding_service import embed_query


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    repository_id: uuid.UUID
    file_path: str
    language: str | None
    start_line: int
    end_line: int
    content: str
    similarity: float


def search_similar_chunks(
    repository_id: uuid.UUID,
    query: str,
    db: Session,
    limit: int = 5,
    client: Any = None,
) -> list[RetrievedChunk]:
    """Retrieve the most semantically relevant code chunks filtered by repository_id."""
    if limit <= 0 or limit > 50:
        raise ValueError("limit must be between 1 and 50")

    query_embedding = embed_query(query, client=client)
    distance_expr = CodeChunk.embedding.cosine_distance(query_embedding).label(
        "distance"
    )

    rows = db.execute(
        select(CodeChunk, File.file_path, File.language, distance_expr)
        .join(File, CodeChunk.file_id == File.id)
        .where(
            CodeChunk.repository_id == repository_id,
            CodeChunk.embedding.is_not(None),
        )
        .order_by(distance_expr.asc())
        .limit(limit)
    ).all()

    return [
        RetrievedChunk(
            chunk_id=chunk.id,
            repository_id=chunk.repository_id,
            file_path=file_path,
            language=language,
            start_line=chunk.start_line,
            end_line=chunk.end_line,
            content=chunk.content,
            similarity=max(0.0, 1.0 - float(distance)),
        )
        for chunk, file_path, language, distance in rows
    ]
