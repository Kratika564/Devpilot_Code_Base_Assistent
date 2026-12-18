import json
from pathlib import Path
from types import SimpleNamespace
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import delete, select

from auth import hash_password
from database import SessionLocal
from main import app
from models import EMBEDDING_DIMENSION, Conversation, Message, Repository, User
from services.embedding_service import embed_repository_chunks
from services.indexing_service import index_repository
from services.llm_provider import LLMProviderError, OllamaProvider, OpenAIProvider


class _FakeStream:
    def __init__(self, events, fail_after: int | None = None):
        self._events = list(events)
        self._fail_after = fail_after
        self._index = 0
        self.closed = False

    def __iter__(self):
        return self

    def __next__(self):
        if self._fail_after is not None and self._index >= self._fail_after:
            raise RuntimeError("mid-stream failure")
        if self._index >= len(self._events):
            raise StopIteration
        item = self._events[self._index]
        self._index += 1
        return item

    def close(self):
        self.closed = True


def _parse_sse_events(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event: "):
                event_name = line[len("event: ") :]
            elif line.startswith("data: "):
                data_lines.append(line[len("data: ") :])
        events.append((event_name, json.loads("\n".join(data_lines))))
    return events


def _semantic_vector(text: str) -> list[float]:
    lowered = text.lower()
    vec = [0.0] * EMBEDDING_DIMENSION
    for keyword, idx in [
        ("invoice", 0),
        ("tax", 1),
        ("total", 2),
        ("subtotal", 3),
        ("billing", 4),
    ]:
        if keyword in lowered:
            vec[idx] = 1.0
    if not any(vec):
        vec[10] = 1.0
    return vec


class _FakeEmbedClient:
    class _Emb:
        def create(self, model: str, input: list[str]):
            return SimpleNamespace(
                data=[
                    SimpleNamespace(index=i, embedding=_semantic_vector(t))
                    for i, t in enumerate(input)
                ]
            )

    def __init__(self):
        self.embeddings = self._Emb()


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def cleanup_db_users():
    emails: list[str] = []
    yield emails
    if emails:
        with SessionLocal() as db:
            db.execute(delete(User).where(User.email.in_(emails)))
            db.commit()


def _setup_user_and_repo(
    client: TestClient,
    tmp_path: Path,
    cleanup_db_users: list[str],
    label: str = "stream",
) -> tuple[User, Repository, dict[str, str]]:
    repo_dir = tmp_path / f"repo_{uuid.uuid4().hex[:6]}"
    (repo_dir / "billing").mkdir(parents=True)
    (repo_dir / "billing" / "invoice.py").write_text(
        "def calculate_invoice_total(subtotal: float, tax_rate: float) -> float:\n"
        '    """Compute final invoice amount including sales tax."""\n'
        "    tax_amount = subtotal * tax_rate\n"
        "    return round(subtotal + tax_amount, 2)\n",
        encoding="utf-8",
    )

    suffix = uuid.uuid4().hex[:8]
    email = f"{label}_{suffix}@example.com"
    password = "StrongPassword123!"
    cleanup_db_users.append(email)

    reg_resp = client.post(
        "/api/auth/register",
        json={"username": f"{label}_{suffix}", "email": email, "password": password},
    )
    assert reg_resp.status_code == 201
    user_id = uuid.UUID(reg_resp.json()["id"])

    token = client.post(
        "/api/auth/login", json={"email": email, "password": password}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    with SessionLocal() as db:
        user = db.get(User, user_id)
        repo = Repository(
            id=uuid.uuid4(),
            user_id=user_id,
            name=f"repo-{suffix}",
            github_url=f"https://github.com/octocat/repo-{suffix}",
            local_path=str(repo_dir),
            indexing_status="pending",
        )
        db.add(repo)
        db.commit()
        index_repository(repo, db)
        embed_repository_chunks(repo.id, db, client=_FakeEmbedClient())
        db.refresh(repo)
        db.refresh(user)
        return user, repo, headers


def test_openai_provider_stream_generate_and_error():
    events = [
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Hello "))]),
        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="world!"))]),
    ]
    stream = _FakeStream(events)
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: stream)
        )
    )
    provider = OpenAIProvider(client=fake_client)
    chunks = list(
        provider.stream_generate(
            "sys", [{"role": "user", "content": "hi"}], "gpt-4o-mini"
        )
    )
    assert chunks == ["Hello ", "world!"]
    assert stream.closed is True

    failing_stream = _FakeStream(events, fail_after=1)
    failing_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: failing_stream)
        )
    )
    failing_provider = OpenAIProvider(client=failing_client)
    gen = failing_provider.stream_generate(
        "sys", [{"role": "user", "content": "hi"}], "gpt-4o-mini"
    )
    assert next(gen) == "Hello "
    with pytest.raises(LLMProviderError):
        next(gen)
    assert failing_stream.closed is True


def test_ollama_provider_stream_generate():
    ndjson = (
        json.dumps({"message": {"content": "Part 1 "}, "done": False})
        + "\n"
        + json.dumps({"message": {"content": "Part 2"}, "done": True})
        + "\n"
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(
                200, json={"models": [{"name": "qwen2.5-coder:3b"}]}
            )
        return httpx.Response(200, content=ndjson)

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OllamaProvider(http_client=http_client)
    chunks = list(
        provider.stream_generate(
            "sys", [{"role": "user", "content": "hi"}], "qwen2.5-coder:3b"
        )
    )
    assert chunks == ["Part 1 ", "Part 2"]


def test_sse_stream_endpoint_saves_answer_and_handles_errors_and_disconnect(
    client: TestClient,
    tmp_path: Path,
    cleanup_db_users: list[str],
    monkeypatch,
):
    user, repo, headers = _setup_user_and_repo(client, tmp_path, cleanup_db_users)

    # Unauthenticated -> 401
    assert (
        client.post(
            f"/api/repositories/{repo.id}/ask/stream",
            json={"question": "test"},
        ).status_code
        == 401
    )

    monkeypatch.setattr(
        "services.retrieval_service.embed_query",
        lambda q, client=None: _semantic_vector(q),
    )

    # 1. Successful progressive SSE stream -> saves conversation + messages
    ok_stream = _FakeStream(
        [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="See "))]),
            SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content="`billing/invoice.py:1-4`.")
                    )
                ]
            ),
        ]
    )
    ok_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: ok_stream)
        )
    )
    monkeypatch.setattr(
        "services.rag_service.resolve_provider_and_model",
        lambda provider_name, model=None, provider_override=None: (
            OpenAIProvider(client=ok_client),
            model or "gpt-4o-mini",
        ),
    )

    with client.stream(
        "POST",
        f"/api/repositories/{repo.id}/ask/stream",
        json={"question": "How is invoice total calculated?", "provider": "openai"},
        headers=headers,
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        body = "".join(resp.iter_text())

    parsed = _parse_sse_events(body)
    assert [name for name, _data in parsed] == ["chunk", "chunk", "done"]
    assert parsed[0][1]["delta"] == "See "
    assert parsed[1][1]["delta"] == "`billing/invoice.py:1-4`."
    done_data = parsed[2][1]
    assert done_data["answer"] == "See `billing/invoice.py:1-4`."
    assert done_data["found_relevant_context"] is True
    assert done_data["citations"][0]["file_path"] == "billing/invoice.py"
    conv_id = uuid.UUID(done_data["conversation_id"])

    with SessionLocal() as db:
        msgs = db.scalars(
            select(Message)
            .where(Message.conversation_id == conv_id)
            .order_by(Message.created_at.asc())
        ).all()
        assert [(m.role, m.content) for m in msgs] == [
            ("user", "How is invoice total calculated?"),
            ("assistant", "See `billing/invoice.py:1-4`."),
        ]

    # 2. Mid-stream error -> emits structured error event, does NOT persist partial message
    err_stream = _FakeStream(
        [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Partial "))])],
        fail_after=1,
    )
    err_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: err_stream)
        )
    )
    monkeypatch.setattr(
        "services.rag_service.resolve_provider_and_model",
        lambda provider_name, model=None, provider_override=None: (
            OpenAIProvider(client=err_client),
            model or "gpt-4o-mini",
        ),
    )

    with client.stream(
        "POST",
        f"/api/repositories/{repo.id}/ask/stream",
        json={
            "question": "How does invoice tax total handle partial failure?",
            "provider": "openai",
            "conversation_id": str(conv_id),
        },
        headers=headers,
    ) as resp:
        assert resp.status_code == 200
        err_body = "".join(resp.iter_text())

    err_events = _parse_sse_events(err_body)
    assert err_events[0] == ("chunk", {"delta": "Partial "})
    assert err_events[1][0] == "error"
    assert err_events[1][1]["code"] == "provider_error"
    assert err_stream.closed is True

    with SessionLocal() as db:
        msgs_after_err = db.scalars(
            select(Message).where(Message.conversation_id == conv_id)
        ).all()
        assert len(msgs_after_err) == 2

    # 3. Client disconnect -> closes provider stream and does NOT persist partial answer
    disc_stream = _FakeStream(
        [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Chunk 1 "))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Chunk 2"))]),
        ]
    )
    disc_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **_kwargs: disc_stream)
        )
    )
    monkeypatch.setattr(
        "services.rag_service.resolve_provider_and_model",
        lambda provider_name, model=None, provider_override=None: (
            OpenAIProvider(client=disc_client),
            model or "gpt-4o-mini",
        ),
    )

    disconnect_calls = 0

    async def fake_is_disconnected(_self):
        nonlocal disconnect_calls
        disconnect_calls += 1
        return disconnect_calls >= 3

    monkeypatch.setattr("starlette.requests.Request.is_disconnected", fake_is_disconnected)

    with client.stream(
        "POST",
        f"/api/repositories/{repo.id}/ask/stream",
        json={
            "question": "How does invoice tax total handle cancel?",
            "provider": "openai",
            "conversation_id": str(conv_id),
        },
        headers=headers,
    ) as resp:
        assert resp.status_code == 200
        disc_body = "".join(resp.iter_text())

    disc_events = _parse_sse_events(disc_body)
    assert disc_events == [("chunk", {"delta": "Chunk 1 "})]
    assert disc_stream.closed is True

    with SessionLocal() as db:
        msgs_after_disc = db.scalars(
            select(Message).where(Message.conversation_id == conv_id)
        ).all()
        assert len(msgs_after_disc) == 2


def test_live_sse_streaming_with_gemini_and_ollama(
    client: TestClient,
    tmp_path: Path,
    cleanup_db_users: list[str],
):
    _user, repo, headers = _setup_user_and_repo(
        client, tmp_path, cleanup_db_users, label="live_sse"
    )
    # Re-embed with real Gemini embeddings so retrieval uses real vectors
    with SessionLocal() as db:
        from models import CodeChunk

        db.execute(delete(CodeChunk).where(CodeChunk.repository_id == repo.id))
        db.commit()
        repo_db = db.get(Repository, repo.id)
        from models import File

        db.execute(delete(File).where(File.repository_id == repo.id))
        db.commit()
        index_repository(repo_db, db)
        embed_repository_chunks(repo.id, db)

    # Live Gemini SSE stream (defaults to gemini provider when GEMINI_API_KEY is configured)
    with client.stream(
        "POST",
        f"/api/repositories/{repo.id}/ask/stream",
        json={
            "question": "How does calculate_invoice_total compute the final amount?",
            "model": "gemini-2.5-flash",
        },
        headers=headers,
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        gemini_body = "".join(resp.iter_text())

    gemini_events = _parse_sse_events(gemini_body)
    gemini_chunks = [d["delta"] for e, d in gemini_events if e == "chunk"]
    assert len(gemini_chunks) >= 1
    assert gemini_events[-1][0] == "done"
    gemini_done = gemini_events[-1][1]
    assert gemini_done["provider"] == "gemini"
    assert gemini_done["found_relevant_context"] is True
    assert gemini_done["citations"][0]["file_path"] == "billing/invoice.py"
    assert gemini_done["answer"] == "".join(gemini_chunks).strip()

    # Live Ollama SSE stream on the same repository
    with client.stream(
        "POST",
        f"/api/repositories/{repo.id}/ask/stream",
        json={
            "question": "Which file and lines define calculate_invoice_total?",
            "provider": "ollama",
            "model": "qwen2.5-coder:3b",
        },
        headers=headers,
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        ollama_body = "".join(resp.iter_text())

    ollama_events = _parse_sse_events(ollama_body)
    ollama_chunks = [d["delta"] for e, d in ollama_events if e == "chunk"]
    assert len(ollama_chunks) >= 2
    assert ollama_events[-1][0] == "done"
    ollama_done = ollama_events[-1][1]
    assert ollama_done["provider"] == "ollama"
    assert ollama_done["citations"][0]["file_path"] == "billing/invoice.py"

    # Verify both completed answers were saved in PostgreSQL messages table
    with SessionLocal() as db:
        convs = db.scalars(
            select(Conversation).where(Conversation.repository_id == repo.id)
        ).all()
        assert len(convs) == 2
        for conv in convs:
            msgs = db.scalars(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at.asc())
            ).all()
            assert [m.role for m in msgs] == ["user", "assistant"]
