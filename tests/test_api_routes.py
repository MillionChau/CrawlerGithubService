import base64
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core import rbac as rbac_module
from app.main import app


def _make_jwt(secret: str, roles=None, user_id="admin-1") -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    payload_dict = {
        "sub": user_id,
        "user_id": user_id,
        "roles": roles or ["Admin"],
        "exp": int(time.time()) + 3600,
    }
    payload = base64.urlsafe_b64encode(json.dumps(payload_dict).encode()).rstrip(b"=").decode()
    signing_input = f"{header}.{payload}".encode("utf-8")
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()).rstrip(b"=").decode()
    return f"{header}.{payload}.{sig}"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(rbac_module, "JWT_SECRET", "test-crawler-jwt-secret-123456")
    return TestClient(app)


def test_root_endpoint(client):
    res = client.get("/")
    assert res.status_code == 200
    assert res.json()["service"] == "CrawlerGithubService"


def test_crawl_endpoints_require_admin_role(client):
    unauth = client.get("/api/v1/crawl/history")
    assert unauth.status_code == 401

    member_jwt = _make_jwt("test-crawler-jwt-secret-123456", roles=["Member"], user_id="member-1")
    forbidden = client.get("/api/v1/crawl/history", headers={"Authorization": f"Bearer {member_jwt}"})
    assert forbidden.status_code == 403


def test_crawl_history_and_stop_with_admin_jwt(client):
    admin_jwt = _make_jwt("test-crawler-jwt-secret-123456", roles=["Admin"])
    headers = {"Authorization": f"Bearer {admin_jwt}"}

    with patch("app.api.crawl_history.mongo_client") as mock_mongo, patch(
        "app.api.crawl_history.crawl_control"
    ) as mock_control:
        mock_mongo.get_crawl_logs = AsyncMock(return_value=(1, [{"session_id": "sess-1", "status": "SUCCESS"}]))
        mock_mongo.get_crawl_log_by_id = AsyncMock(return_value={"session_id": "sess-1", "status": "RUNNING"})
        mock_mongo.update_crawl_log = AsyncMock(return_value=True)
        mock_control.get_active_sessions.return_value = ["sess-1"]

        hist_res = client.get("/api/v1/crawl/history", headers=headers)
        assert hist_res.status_code == 200

        stop_res = client.post("/api/v1/crawl/stop", headers=headers, json={"session_id": "sess-1"})
        assert stop_res.status_code == 200
        assert stop_res.json()["status"] == "success"
        mock_control.request_stop.assert_called_once_with(session_id="sess-1")


def test_public_tech_reports_list_and_detail(client):
    with patch("app.api.tech_reports.mongo_client") as mock_mongo:
        mock_mongo.get_tech_reports = AsyncMock(
            return_value=(1, [{"id": "rep-1", "slug": "rust-2026", "title": "Rust 2026", "status": "PUBLISHED"}])
        )
        mock_mongo.get_tech_report_by_id_or_slug = AsyncMock(
            return_value={"id": "rep-1", "slug": "rust-2026", "title": "Rust 2026", "status": "PUBLISHED"}
        )

        list_res = client.get("/api/v1/reports")
        assert list_res.status_code == 200

        detail_res = client.get("/api/v1/reports/rust-2026")
        assert detail_res.status_code == 200
        assert detail_res.json()["slug"] == "rust-2026"


def test_forecast_and_trend_series_are_consistent(client):
    clean_go = [
        {
            "language": "Go",
            "current_score": 85.0,
            "health_level": "HEALTHY",
            "repository_count": 1200,
            "total_stars": 500000,
            "direction": "up",
            "growth": "+2.4%",
            "net_change": 2.0,
            "points": [83.0, 83.5, 84.0, 84.5, 85.5, 85.0],
            "snapshots": [
                {"snapshot_date": "2026-06-01", "health_score": 83.0},
                {"snapshot_date": "2026-07-01", "health_score": 83.5},
                {"snapshot_date": "2026-08-01", "health_score": 84.0},
                {"snapshot_date": "2026-09-01", "health_score": 84.5},
                {"snapshot_date": "2026-10-01", "health_score": 85.5},
                {"snapshot_date": "2026-11-01", "health_score": 85.0},
            ],
        }
    ]

    with patch("app.api.analytics.DatabaseDataLoader.get_aggregated_clean_language_evaluations", AsyncMock(return_value=clean_go)), patch(
        "app.api.analytics.mongo_client.get_system_overview", AsyncMock(return_value={"total_repositories": 55155, "health_distribution": {}, "recent_crawls_7d": []})
    ):
        trend_res = client.get("/analytics/tech-dashboard/trend-series?languages=Go")
        forecast_res = client.get("/analytics/forecast?technology=Go&steps=3&metric=health_score")

        assert trend_res.status_code == 200
        assert forecast_res.status_code == 200

        trend_series = trend_res.json()["series"][0]
        forecast_history = forecast_res.json()["history"]

        assert [h["value"] for h in forecast_history] == trend_series["points"]
        assert forecast_history[-1]["value"] == trend_series["current_score"]

