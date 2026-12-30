"""Tests for health endpoint, config URL normalization, and policy loading."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from app.config import load_default_policy, normalize_database_url, parse_cors_origins
from app.db.session import get_db
from app.main import app


def _override_get_db_with(result_value: int):
    def _fake_db():
        mock_session = MagicMock()
        mock_session.execute.return_value.scalar_one.return_value = result_value
        yield mock_session

    return _fake_db


def test_health_endpoint_returns_ok() -> None:
    app.dependency_overrides[get_db] = _override_get_db_with(1)
    try:
        client = TestClient(app)
        response = client.get("/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}


def test_health_endpoint_returns_503_when_db_down() -> None:
    app.dependency_overrides[get_db] = _override_get_db_with(0)
    try:
        client = TestClient(app)
        response = client.get("/health")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 503


def test_normalize_database_url_variants() -> None:
    assert (
        normalize_database_url("postgres://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )
    assert (
        normalize_database_url("postgresql+psycopg://user:pass@host:5432/db")
        == "postgresql+psycopg://user:pass@host:5432/db"
    )


def test_default_policy_loads_without_floats() -> None:
    policy = load_default_policy()
    assert policy["policy_version"] == "v1.0-sme-unsecured"
    assert isinstance(policy["benchmark_annual_interest_rate_pct"], Decimal)
    for section in ("hard_knockouts", "refer_thresholds"):
        for value in policy[section].values():
            assert not isinstance(value, float)


def test_parse_cors_origins_env_and_default() -> None:
    assert parse_cors_origins(None) == ("http://localhost:5173", "http://127.0.0.1:5173")
    assert parse_cors_origins("  http://localhost:5173 , http://127.0.0.1:5173 , ") == (
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )
