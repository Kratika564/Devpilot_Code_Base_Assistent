from pathlib import Path
from types import SimpleNamespace
import uuid

import httpx2
from openai import APIConnectionError, RateLimitError
import pytest
from sqlalchemy import delete, select

from auth import hash_password
from database import SessionLocal
from models import EMBEDDING_DIMENSION, CodeChunk, Repository, User
from services.embedding_service import (
    OPENAI_EMBEDDING_MODEL,
    EmbeddingDimensionError,
    EmbeddingError,
    EmbeddingRateLimitError,
    embed_repository_chunks,
    generate_embeddings,
)
from services.indexing_service import index_repository
from services.retrieval_service import search_similar_chunks


class _FakeEmbeddingsAPI:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    def create(self, model: str, input: list[str]):
        self.calls.append({"model": model, "input": list(input)})
        return self._handler(model, input)


class _FakeOpenAIClient:
    def __init__(self, handler):
        self.embeddings = _FakeEmbeddingsAPI(handler)


@pytest.fixture
def cleanup_db_users():
    emails: list[str] = []
    yield emails
    if emails:
        with SessionLocal() as db:
            db.execute(delete(User).where(User.email.in_(emails)))
            db.commit()


def _unit_vector(dim_index: int) -> list[float]:
    vec = [0.0] * EMBEDDING_DIMENSION
    vec[dim_index] = 1.0
    return vec


def _semantic_vector(text: str) -> list[float]:
    """Deterministic 1536-dim feature vector for testing pgvector cosine similarity."""
    lowered = text.lower()
    vec = [0.0] * EMBEDDING_DIMENSION
    features = [
        ("invoice", 0),
        ("tax", 1),
        ("total", 2),
        ("subtotal", 3),
        ("currency", 4),
        ("format", 5),
        ("jwt", 6),
        ("token", 7),
    ]
    for keyword, idx in features:
        if keyword in lowered:
            vec[idx] = 1.0
    if not any(vec):
        vec[10] = 1.0
    return vec


def _make_rate_limit_error(message: str = "rate limit") -> RateLimitError:
    request = httpx2.Request("POST", "https://api.openai.com/v1/embeddings")
    response = httpx2.Response(429, request=request)
    return RateLimitError(message, response=response, body=None)


def test_generate_embeddings_batches_and_preserves_order():
    def handler(model: str, batch: list[str]):
        assert model == OPENAI_EMBEDDING_MODEL
        items = [
            SimpleNamespace(
                index=i,
                embedding=_unit_vector(len(text) % EMBEDDING_DIMENSION),
            )
            for i, text in enumerate(batch)
        ]
        return SimpleNamespace(data=list(reversed(items)))

    client = _FakeOpenAIClient(handler)
    vectors = generate_embeddings(
        ["alpha", "beta12", "gamma123", "delta1234", "eps"],
        batch_size=2,
        client=client,
    )

    assert len(client.embeddings.calls) == 3
    assert [len(c["input"]) for c in client.embeddings.calls] == [2, 2, 1]
    assert len(vectors) == 5
    assert all(len(v) == EMBEDDING_DIMENSION for v in vectors)
    assert vectors[0][len("alpha")] == 1.0
    assert vectors[2][len("gamma123")] == 1.0


def test_generate_embeddings_handles_missing_item_index():
    def handler(_model: str, batch: list[str]):
        items = [
            SimpleNamespace(index=None, embedding=_unit_vector(i))
            for i in range(len(batch))
        ]
        return SimpleNamespace(data=items)

    client = _FakeOpenAIClient(handler)
    vectors = generate_embeddings(["first", "second", "third"], batch_size=3, client=client)
    assert len(vectors) == 3
    assert vectors[0][0] == 1.0
    assert vectors[1][1] == 1.0
    assert vectors[2][2] == 1.0


def test_generate_embeddings_rejects_incorrect_dimension():
    def handler(_model: str, batch: list[str]):
        return SimpleNamespace(
            data=[
                SimpleNamespace(index=i, embedding=[0.1] * 512)
                for i in range(len(batch))
            ]
        )

    client = _FakeOpenAIClient(handler)
    with pytest.raises(EmbeddingDimensionError):
        generate_embeddings(["hello world"], client=client)


def test_generate_embeddings_retries_rate_limit_then_raises():
    attempts = 0

    def handler(_model: str, _batch: list[str]):
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            raise _make_rate_limit_error("rate limit")
        return SimpleNamespace(
            data=[SimpleNamespace(index=0, embedding=_unit_vector(0))]
        )

    client = _FakeOpenAIClient(handler)
    vectors = generate_embeddings(
        ["retry me"],
        client=client,
        max_retries=2,
        retry_base_seconds=0.01,
    )
    assert attempts == 2
    assert len(vectors) == 1

    def always_rate_limited(_model: str, _batch: list[str]):
        raise _make_rate_limit_error("rate limit")

    failing_client = _FakeOpenAIClient(always_rate_limited)
    with pytest.raises(EmbeddingRateLimitError):
        generate_embeddings(
            ["still limited"],
            client=failing_client,
            max_retries=1,
            retry_base_seconds=0.01,
        )

    quota_attempts = 0

    def quota_exhausted(_model: str, _batch: list[str]):
        nonlocal quota_attempts
        quota_attempts += 1
        raise _make_rate_limit_error("You have no credits remaining.")

    quota_client = _FakeOpenAIClient(quota_exhausted)
    with pytest.raises(EmbeddingRateLimitError):
        generate_embeddings(
            ["no credits"],
            client=quota_client,
            max_retries=3,
            retry_base_seconds=0.01,
        )
    assert quota_attempts == 1


def test_generate_embeddings_handles_connection_failure():
    request = httpx2.Request("POST", "https://api.openai.com/v1/embeddings")

    def failing_handler(_model: str, _batch: list[str]):
        raise APIConnectionError(request=request)

    client = _FakeOpenAIClient(failing_handler)
    with pytest.raises(EmbeddingError):
        generate_embeddings(
            ["hello"],
            client=client,
            max_retries=1,
            retry_base_seconds=0.01,
        )


def test_index_embed_unchanged_skip_and_pgvector_search(
    tmp_path: Path, cleanup_db_users: list[str]
):
    repo_a_dir = tmp_path / "repo_a"
    repo_b_dir = tmp_path / "repo_b"
    (repo_a_dir / "billing").mkdir(parents=True)
    (repo_b_dir / "auth").mkdir(parents=True)

    (repo_a_dir / "billing" / "invoice.py").write_text(
        "def calculate_invoice_total(subtotal: float, tax_rate: float) -> float:\n"
        '    """Compute final invoice amount including sales tax."""\n'
        "    tax_amount = subtotal * tax_rate\n"
        "    return round(subtotal + tax_amount, 2)\n",
        encoding="utf-8",
    )
    (repo_a_dir / "billing" / "formatter.py").write_text(
        "def format_currency(amount: float) -> str:\n"
        "    return f'${amount:,.2f}'\n",
        encoding="utf-8",
    )
    (repo_b_dir / "auth" / "tokens.py").write_text(
        "def verify_jwt_token(token: str) -> bool:\n"
        '    """Validate JWT signature and claims."""\n'
        "    return bool(token)\n",
        encoding="utf-8",
    )

    def semantic_handler(model: str, batch: list[str]):
        assert model == OPENAI_EMBEDDING_MODEL
        return SimpleNamespace(
            data=[
                SimpleNamespace(index=i, embedding=_semantic_vector(text))
                for i, text in enumerate(batch)
            ]
        )

    fake_client = _FakeOpenAIClient(semantic_handler)

    suffix = uuid.uuid4().hex[:8]
    email = f"embed_{suffix}@example.com"
    cleanup_db_users.append(email)

    with SessionLocal() as db:
        user = User(
            id=uuid.uuid4(),
            username=f"embed_{suffix}",
            email=email,
            hashed_password=hash_password("StrongPassword123!"),
        )
        repo_a = Repository(
            id=uuid.uuid4(),
            user_id=user.id,
            name="billing-app",
            github_url=f"https://github.com/octocat/billing-{suffix}",
            local_path=str(repo_a_dir),
            indexing_status="pending",
        )
        repo_b = Repository(
            id=uuid.uuid4(),
            user_id=user.id,
            name="other-app",
            github_url=f"https://github.com/octocat/other-{suffix}",
            local_path=str(repo_b_dir),
            indexing_status="pending",
        )
        db.add_all([user, repo_a, repo_b])
        db.commit()

        # Index both repositories
        index_repository(repo_a, db)
        index_repository(repo_b, db)

        # Embed chunks in batches (batch_size=1 tests multi-batch persistence)
        sync_a = embed_repository_chunks(
            repo_a.id, db, batch_size=1, client=fake_client
        )
        sync_b = embed_repository_chunks(
            repo_b.id, db, batch_size=1, client=fake_client
        )
        assert sync_a.chunks_embedded == 2
        assert sync_a.chunks_unchanged == 0
        assert sync_b.chunks_embedded == 1

        # Verify embeddings stored with exact 1536 dimension in PostgreSQL
        chunks_a = db.scalars(
            select(CodeChunk).where(CodeChunk.repository_id == repo_a.id)
        ).all()
        assert len(chunks_a) == 2
        for chunk in chunks_a:
            assert chunk.embedding is not None
            assert len(chunk.embedding) == EMBEDDING_DIMENSION

        # Re-indexing unchanged files + running embed_repository_chunks avoids re-embedding
        calls_before = len(fake_client.embeddings.calls)
        index_repository(repo_a, db)
        sync_a_again = embed_repository_chunks(
            repo_a.id, db, client=fake_client
        )
        assert sync_a_again.chunks_embedded == 0
        assert sync_a_again.chunks_unchanged == 2
        assert len(fake_client.embeddings.calls) == calls_before

        # Search for known function in repo_a using pgvector cosine similarity
        results_a = search_similar_chunks(
            repository_id=repo_a.id,
            query="How is the invoice total and tax calculated?",
            db=db,
            limit=2,
            client=fake_client,
        )
        assert len(results_a) == 2
        top = results_a[0]
        assert top.repository_id == repo_a.id
        assert top.file_path == "billing/invoice.py"
        assert top.start_line == 1
        assert top.end_line == 4
        assert "calculate_invoice_total" in top.content
        assert all(r.repository_id == repo_a.id for r in results_a)

        # Repository filtering: searching repo_b only returns repo_b chunks
        results_b = search_similar_chunks(
            repository_id=repo_b.id,
            query="How is the invoice total and tax calculated?",
            db=db,
            limit=5,
            client=fake_client,
        )
        assert len(results_b) == 1
        assert results_b[0].repository_id == repo_b.id
        assert results_b[0].file_path == "auth/tokens.py"
        assert "verify_jwt_token" in results_b[0].content
