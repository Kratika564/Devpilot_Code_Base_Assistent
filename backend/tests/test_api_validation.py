import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError

from database import SessionLocal
from main import app
from models import Conversation, Repository, User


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


def test_health_endpoint_success_and_db_failure(client: TestClient, monkeypatch):
    ok_resp = client.get("/health")
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {"status": "ok", "database": "connected"}

    class _FailingSession:
        def execute(self, *_args, **_kwargs):
            raise SQLAlchemyError("db unavailable")

        def close(self):
            pass

    monkeypatch.setattr("database.SessionLocal", lambda: _FailingSession())
    err_resp = client.get("/health")
    assert err_resp.status_code == 503
    assert err_resp.json()["detail"] == "Database connection failed"


def test_api_validation_invalid_uuids_missing_resources_and_cross_repo_conversation(
    client: TestClient, cleanup_db_users: list[str]
):
    suffix = uuid.uuid4().hex[:8]
    email = f"val_{suffix}@example.com"
    password = "StrongPassword123!"
    cleanup_db_users.append(email)

    client.post(
        "/api/auth/register",
        json={"username": f"val_{suffix}", "email": email, "password": password},
    )
    token = client.post(
        "/api/auth/login", json={"email": email, "password": password}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Invalid UUID format -> 422
    assert client.get("/api/repositories/not-a-uuid", headers=headers).status_code == 422
    assert (
        client.post("/api/repositories/not-a-uuid/index", headers=headers).status_code
        == 422
    )

    # Nonexistent repository UUID -> 404
    missing_id = uuid.uuid4()
    assert client.get(f"/api/repositories/{missing_id}", headers=headers).status_code == 404
    assert (
        client.post(f"/api/repositories/{missing_id}/index", headers=headers).status_code
        == 404
    )
    assert (
        client.delete(f"/api/repositories/{missing_id}", headers=headers).status_code
        == 404
    )

    # Blank question -> 422
    assert (
        client.post(
            f"/api/repositories/{missing_id}/ask",
            json={"question": "   "},
            headers=headers,
        ).status_code
        == 422
    )

    # Cross-repository conversation mismatch -> 400
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).one()
        repo_1 = Repository(
            id=uuid.uuid4(),
            user_id=user.id,
            name="r1",
            github_url=f"https://github.com/octocat/r1-{suffix}",
            indexing_status="completed",
        )
        repo_2 = Repository(
            id=uuid.uuid4(),
            user_id=user.id,
            name="r2",
            github_url=f"https://github.com/octocat/r2-{suffix}",
            indexing_status="completed",
        )
        conv_1 = Conversation(
            id=uuid.uuid4(),
            user_id=user.id,
            repository_id=repo_1.id,
            title="Repo 1 chat",
        )
        db.add_all([repo_1, repo_2, conv_1])
        db.commit()
        repo_2_id = repo_2.id
        conv_1_id = conv_1.id

    mismatch_resp = client.post(
        f"/api/repositories/{repo_2_id}/ask",
        json={"question": "Hello?", "conversation_id": str(conv_1_id)},
        headers=headers,
    )
    assert mismatch_resp.status_code == 400
    assert (
        mismatch_resp.json()["detail"]
        == "Conversation does not belong to the specified repository"
    )
