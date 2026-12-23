import base64

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.errors import install_error_handlers
from app.main import app


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("STORAGE_BACKEND", "localfs")
    monkeypatch.setenv("STORAGE_LOCAL_PATH", str(tmp_path / "storage"))
    monkeypatch.setenv("DEPLOY_MODE", "local")
    monkeypatch.setenv("JWT_SECRET", "test-secret-0123456789-0123456789")
    monkeypatch.setenv("ENCRYPTION_MASTER_KEY", base64.b64encode(bytes(range(32))).decode())
    with TestClient(app) as test_client:
        yield test_client


def test_live_and_request_id(client):
    response = client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "live"}
    assert response.headers["x-request-id"]


def test_ready_is_fail_closed(client):
    orig_app_engine = client.app.state.app_engine
    client.app.state.app_engine = None
    client.app.state.readiness_checker._cached = None
    try:
        response = client.get("/health/ready")
        assert response.status_code == 503
        assert response.headers["content-type"].startswith("application/problem+json")
    finally:
        client.app.state.app_engine = orig_app_engine
        client.app.state.readiness_checker._cached = None


def test_not_found_problem(client):
    response = client.get("/missing")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == 404
    assert body["type"] == "about:blank"
    assert body["code"] == "HTTP_404"
    assert body["request_id"] == response.headers["x-request-id"]


def test_validation_problem():
    test_app = FastAPI()
    install_error_handlers(test_app)

    @test_app.get("/items/{item_id}")
    def item(item_id: int):
        return {"item_id": item_id}

    response = TestClient(test_app).get("/items/not-an-integer")
    assert response.status_code == 422
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == 422
    assert body["code"] == "REQUEST_VALIDATION_FAILED"
    assert body["request_id"] == response.headers["x-request-id"]


def test_settings_rejects_placeholder_secrets(monkeypatch):
    from pydantic import ValidationError

    from app.core.config import Settings

    monkeypatch.setenv("DEPLOY_MODE", "local")
    monkeypatch.setenv("JWT_SECRET", "replace-with-at-least-32-random-bytes")
    monkeypatch.setenv("ENCRYPTION_MASTER_KEY", "not-base64")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
