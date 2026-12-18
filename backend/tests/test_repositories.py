from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import delete

from database import SessionLocal
from main import app
from models import Repository, User
from services.git_service import (
    InvalidGitHubURLError,
    delete_repository_directory,
    parse_github_url,
)

PUBLIC_TEST_REPO_URL = "https://github.com/octocat/Hello-World"


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def cleanup_state():
    emails: list[str] = []
    repo_dirs: list[tuple[str, uuid.UUID]] = []
    yield emails, repo_dirs
    for local_path, user_id in repo_dirs:
        delete_repository_directory(local_path, user_id)
    if emails:
        with SessionLocal() as db:
            db.execute(delete(User).where(User.email.in_(emails)))
            db.commit()


def _create_and_login_user(
    client: TestClient, emails: list[str], label: str
) -> tuple[uuid.UUID, str]:
    suffix = uuid.uuid4().hex[:8]
    email = f"{label}_{suffix}@example.com"
    password = "StrongPassword123!"
    emails.append(email)

    reg_resp = client.post(
        "/api/auth/register",
        json={
            "username": f"{label}_{suffix}",
            "email": email,
            "password": password,
        },
    )
    assert reg_resp.status_code == 201
    user_id = uuid.UUID(reg_resp.json()["id"])

    login_resp = client.post(
        "/api/auth/login",
        json={"email": email, "password": password},
    )
    assert login_resp.status_code == 200
    token = login_resp.json()["access_token"]
    return user_id, token


def test_parse_github_url_valid():
    info = parse_github_url("https://github.com/octocat/Hello-World.git")
    assert info.owner == "octocat"
    assert info.name == "Hello-World"
    assert info.canonical_url == "https://github.com/octocat/Hello-World"

    info_slash = parse_github_url("https://github.com/octocat/Hello-World/")
    assert info_slash.canonical_url == "https://github.com/octocat/Hello-World"


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        "http://github.com/octocat/Hello-World",
        "https://gitlab.com/octocat/Hello-World",
        "https://github.com.evil.com/octocat/Hello-World",
        "https://user:pass@github.com/octocat/Hello-World",
        "https://github.com/octocat/Hello-World?tab=readme",
        "https://github.com/octocat/Hello-World#readme",
        "https://github.com/octocat/Hello-World/tree/main",
        "https://github.com/octocat/..",
        "file:///etc/passwd",
        "C:\\Windows\\System32",
    ],
)
def test_parse_github_url_rejects_invalid_and_unsafe(bad_url: str):
    with pytest.raises(InvalidGitHubURLError):
        parse_github_url(bad_url)


def test_repositories_require_authentication(client: TestClient):
    resp = client.get("/api/repositories")
    assert resp.status_code == 401

    post_resp = client.post(
        "/api/repositories", json={"github_url": PUBLIC_TEST_REPO_URL}
    )
    assert post_resp.status_code == 401


def test_repository_lifecycle_clone_list_get_ownership_and_delete(
    client: TestClient, cleanup_state
):
    emails, repo_dirs = cleanup_state
    user_a_id, token_a = _create_and_login_user(client, emails, "owner")
    _user_b_id, token_b = _create_and_login_user(client, emails, "other")

    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # 1. Connect and clone public GitHub repository
    create_resp = client.post(
        "/api/repositories",
        json={"github_url": f"{PUBLIC_TEST_REPO_URL}.git"},
        headers=headers_a,
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    repo_id = uuid.UUID(created["id"])

    assert created["owner"] == "octocat"
    assert created["name"] == "Hello-World"
    assert created["github_url"] == PUBLIC_TEST_REPO_URL
    assert created["indexing_status"] == "pending"
    assert created["latest_commit_sha"] is not None
    assert len(created["latest_commit_sha"]) == 40
    assert "local_path" not in created

    # Verify DB record and cloned local directory
    with SessionLocal() as db:
        db_repo = db.get(Repository, repo_id)
        assert db_repo is not None
        assert db_repo.user_id == user_a_id
        assert db_repo.local_path is not None
        local_path = Path(db_repo.local_path)
        repo_dirs.append((db_repo.local_path, user_a_id))

    assert local_path.exists()
    assert (local_path / ".git").exists()
    assert (local_path / "README").exists()

    # 2. Prevent duplicate connection by the same user
    dup_resp = client.post(
        "/api/repositories",
        json={"github_url": PUBLIC_TEST_REPO_URL},
        headers=headers_a,
    )
    assert dup_resp.status_code == 409

    # 3. List repositories (scoped per user)
    list_a = client.get("/api/repositories", headers=headers_a)
    assert list_a.status_code == 200
    assert [r["id"] for r in list_a.json()] == [str(repo_id)]

    list_b = client.get("/api/repositories", headers=headers_b)
    assert list_b.status_code == 200
    assert list_b.json() == []

    # 4. Retrieve details & enforce ownership
    get_a = client.get(f"/api/repositories/{repo_id}", headers=headers_a)
    assert get_a.status_code == 200
    assert get_a.json()["id"] == str(repo_id)

    get_b = client.get(f"/api/repositories/{repo_id}", headers=headers_b)
    assert get_b.status_code == 403

    # 5. Prevent deletion by another user
    del_b = client.delete(f"/api/repositories/{repo_id}", headers=headers_b)
    assert del_b.status_code == 403
    assert local_path.exists()

    # 6. Delete by owner removes DB record and local directory
    del_a = client.delete(f"/api/repositories/{repo_id}", headers=headers_a)
    assert del_a.status_code == 204
    assert not local_path.exists()

    get_after_del = client.get(f"/api/repositories/{repo_id}", headers=headers_a)
    assert get_after_del.status_code == 404


def test_manual_index_endpoint_transitions_pending_to_completed_and_enforces_ownership(
    client: TestClient, cleanup_state, tmp_path: Path, monkeypatch
):
    emails, _repo_dirs = cleanup_state
    user_a_id, token_a = _create_and_login_user(client, emails, "idx_owner")
    _user_b_id, token_b = _create_and_login_user(client, emails, "idx_other")

    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    repo_dir = tmp_path / "sample_project"
    repo_dir.mkdir(parents=True)
    (repo_dir / "app.py").write_text(
        "def verify_token(token: str) -> bool:\n    return bool(token)\n",
        encoding="utf-8",
    )

    with SessionLocal() as db:
        repo = Repository(
            id=uuid.uuid4(),
            user_id=user_a_id,
            name="sample_project",
            github_url=f"https://github.com/octocat/sample-{uuid.uuid4().hex[:6]}",
            local_path=str(repo_dir),
            indexing_status="pending",
        )
        db.add(repo)
        db.commit()
        repo_id = repo.id

    # Non-owner cannot trigger indexing
    assert (
        client.post(f"/api/repositories/{repo_id}/index", headers=headers_b).status_code
        == 403
    )

    from types import SimpleNamespace
    from models import EMBEDDING_DIMENSION

    fake_client = SimpleNamespace(
        embeddings=SimpleNamespace(
            create=lambda model, input: SimpleNamespace(
                data=[
                    SimpleNamespace(index=i, embedding=[0.1] * EMBEDDING_DIMENSION)
                    for i in range(len(input))
                ]
            )
        )
    )
    monkeypatch.setattr(
        "services.embedding_service._get_openai_client", lambda: fake_client
    )

    index_resp = client.post(f"/api/repositories/{repo_id}/index", headers=headers_a)
    assert index_resp.status_code == 200
    data = index_resp.json()
    assert data["indexing_status"] == "completed"
    assert data["files_indexed"] == 1
    assert data["chunks_created"] == 1
    assert data["chunks_embedded"] == 1

    get_resp = client.get(f"/api/repositories/{repo_id}", headers=headers_a)
    assert get_resp.status_code == 200
    assert get_resp.json()["indexing_status"] == "completed"
