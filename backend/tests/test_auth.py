from datetime import timedelta
import uuid

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import delete

from auth import create_access_token, verify_resource_owner
from database import SessionLocal
from main import app
from models import User


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def created_emails():
    emails: list[str] = []
    yield emails
    if emails:
        with SessionLocal() as db:
            db.execute(delete(User).where(User.email.in_(emails)))
            db.commit()


def _unique_user_payload(suffix: str) -> dict[str, str]:
    return {
        "username": f"user_{suffix}",
        "email": f"user_{suffix}@example.com",
        "password": "StrongPassword123!",
    }


def test_register_success(client: TestClient, created_emails: list[str]):
    suffix = uuid.uuid4().hex[:8]
    payload = _unique_user_payload(suffix)
    created_emails.append(payload["email"])

    response = client.post("/api/auth/register", json=payload)
    assert response.status_code == 201
    data = response.json()

    assert data["username"] == payload["username"]
    assert data["email"] == payload["email"]
    assert "id" in data
    assert "created_at" in data
    assert "password" not in data
    assert "hashed_password" not in data

    with SessionLocal() as db:
        db_user = db.get(User, uuid.UUID(data["id"]))
        assert db_user is not None
        assert db_user.hashed_password != payload["password"]
        assert db_user.hashed_password.startswith("$argon2")


def test_register_duplicate_email_fails(
    client: TestClient, created_emails: list[str]
):
    suffix = uuid.uuid4().hex[:8]
    payload = _unique_user_payload(suffix)
    created_emails.append(payload["email"])

    first = client.post("/api/auth/register", json=payload)
    assert first.status_code == 201

    duplicate = client.post(
        "/api/auth/register",
        json={
            "username": f"other_{suffix}",
            "email": payload["email"].upper(),
            "password": "StrongPassword123!",
        },
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Email is already registered"


def test_register_duplicate_username_fails(
    client: TestClient, created_emails: list[str]
):
    suffix = uuid.uuid4().hex[:8]
    payload = _unique_user_payload(suffix)
    other_email = f"other_{suffix}@example.com"
    created_emails.extend([payload["email"], other_email])

    first = client.post("/api/auth/register", json=payload)
    assert first.status_code == 201

    duplicate = client.post(
        "/api/auth/register",
        json={
            "username": payload["username"],
            "email": other_email,
            "password": "StrongPassword123!",
        },
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Username is already taken"


def test_login_success_and_protected_me_endpoint(
    client: TestClient, created_emails: list[str]
):
    suffix = uuid.uuid4().hex[:8]
    payload = _unique_user_payload(suffix)
    created_emails.append(payload["email"])

    register_resp = client.post("/api/auth/register", json=payload)
    assert register_resp.status_code == 201
    registered_user = register_resp.json()

    login_resp = client.post(
        "/api/auth/login",
        json={"email": payload["email"], "password": payload["password"]},
    )
    assert login_resp.status_code == 200
    login_data = login_resp.json()
    assert login_data["token_type"] == "bearer"
    assert isinstance(login_data["access_token"], str)
    assert login_data["user"]["id"] == registered_user["id"]
    assert "hashed_password" not in login_data["user"]

    me_resp = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {login_data['access_token']}"},
    )
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert me_data["id"] == registered_user["id"]
    assert me_data["email"] == payload["email"]
    assert me_data["username"] == payload["username"]
    assert "hashed_password" not in me_data


def test_login_incorrect_password(
    client: TestClient, created_emails: list[str]
):
    suffix = uuid.uuid4().hex[:8]
    payload = _unique_user_payload(suffix)
    created_emails.append(payload["email"])

    register_resp = client.post("/api/auth/register", json=payload)
    assert register_resp.status_code == 201

    login_resp = client.post(
        "/api/auth/login",
        json={"email": payload["email"], "password": "WrongPassword999!"},
    )
    assert login_resp.status_code == 401
    assert login_resp.json()["detail"] == "Invalid email or password"


def test_protected_endpoint_without_or_invalid_token(client: TestClient):
    missing_resp = client.get("/api/auth/me")
    assert missing_resp.status_code == 401

    invalid_resp = client.get(
        "/api/auth/me",
        headers={"Authorization": "Bearer not-a-valid-jwt"},
    )
    assert invalid_resp.status_code == 401


def test_protected_endpoint_with_expired_token(client: TestClient):
    expired_token = create_access_token(
        uuid.uuid4(), expires_delta=timedelta(minutes=-5)
    )
    expired_resp = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert expired_resp.status_code == 401


def test_register_validation_errors(client: TestClient):
    resp = client.post(
        "/api/auth/register",
        json={
            "username": "ab",
            "email": "not-an-email",
            "password": "short",
        },
    )
    assert resp.status_code == 422


def test_verify_resource_owner_enforces_ownership():
    owner_id = uuid.uuid4()
    other_id = uuid.uuid4()
    current_user = User(
        id=owner_id,
        username="owner",
        email="owner@example.com",
        hashed_password="hashed",
    )

    verify_resource_owner(owner_id, current_user)

    with pytest.raises(HTTPException) as exc_info:
        verify_resource_owner(other_id, current_user)
    assert exc_info.value.status_code == 403
