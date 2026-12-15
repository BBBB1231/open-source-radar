"""Exercise the Lambda handler using real API Gateway envelopes and a test index."""

import asyncio
import base64
import json
from datetime import UTC, datetime
from urllib.parse import urlencode

import pytest

from radar import web

# The Lambda adapter dependency is optional for the EC2 and local app.
pytest.importorskip("mangum")
from infra.serverless import radar_lambda

MODES = ("discovery", "historical", "weekly")


@pytest.fixture(autouse=True)
def lambda_environment(monkeypatch):
    # Mangum runs ASGI on the current loop. Other tests may close the default loop.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    monkeypatch.setattr(radar_lambda, "EXPIRES_AT", None)
    try:
        yield
    finally:
        asyncio.set_event_loop(None)
        loop.close()


@pytest.fixture
def index(monkeypatch, tmp_path):
    path = tmp_path / "active.json"
    monkeypatch.delenv("RADAR_TABLE", raising=False)
    monkeypatch.setenv("RADAR_INDEX_PATH", str(path))
    publication = {
        "version": "published-fixture",
        "boards": {
            f"all:{mode}": [
                {"repo_id": str(repo_id), "full_name": f"example/{mode}-{repo_id}"}
                for repo_id in (1, 2, 3)
            ]
            for mode in MODES
        },
        "provenance": {mode: {"source": "Test fixture", "private": "hidden"} for mode in MODES},
    }
    path.write_text(json.dumps(publication))
    return path, publication


def invoke(path, method="GET", headers=None, **query):
    return radar_lambda.handler(
        {
            "version": "2.0",
            "routeKey": "$default",
            "rawPath": path,
            "rawQueryString": urlencode(query),
            "headers": {
                "host": "example.execute-api.us-east-1.amazonaws.com",
                "x-forwarded-proto": "https",
                **(headers or {}),
            },
            "requestContext": {
                "stage": "$default",
                "http": {
                    "method": method, "path": path, "protocol": "HTTP/1.1",
                    "sourceIp": "192.0.2.1", "userAgent": "pytest",
                },
            },
            "isBase64Encoded": False,
        },
        None,
    )


def content(response):
    body = response["body"]
    return base64.b64decode(body).decode() if response["isBase64Encoded"] else body


@pytest.mark.parametrize("path,mime,marker", [
    ("/", "text/html", "Open-Source Radar"),
    ("/static/radar.js", "javascript", "/api/boards?"),
    ("/static/radar.css", "text/css", ".repo-description"),
    ("/health", "application/json", '"status":"ok"'),
])
def test_page_assets_and_health(path, mime, marker):
    get = invoke(path, headers={"origin": "https://another.example"})
    assert get["statusCode"] == 200
    assert mime in get["headers"]["content-type"]
    assert marker in content(get)
    for name, value in radar_lambda.SECURITY_HEADERS.items():
        assert get["headers"][name] == value
    assert not any(key.startswith("access-control-") for key in get["headers"])
    head = invoke(path, method="HEAD")
    assert head["statusCode"] == get["statusCode"]
    assert head["headers"].get("content-length") == get["headers"].get("content-length")
    assert head["body"] == ""
    assert not head["isBase64Encoded"]


@pytest.mark.parametrize("mode", MODES)
def test_boards_and_pagination(index, mode):
    status = invoke("/api/status")
    assert status["statusCode"] == 200
    assert status["headers"]["cache-control"] == "no-store"
    assert json.loads(content(status))["ready"]
    first = json.loads(content(invoke("/api/boards", mode=mode, limit=1)))
    assert first["mode"] == mode
    assert first["items"][0]["full_name"] == f"example/{mode}-1"
    assert first["provenance"][mode] == {"source": "Test fixture"}
    cursor = first["next_cursor"]
    second = json.loads(content(invoke("/api/boards", mode=mode, cursor=cursor)))
    assert [item["repo_id"] for item in second["items"]] == ["2", "3"]
    other_mode = next(other for other in MODES if mode != other)
    assert invoke("/api/boards", mode=other_mode, cursor=cursor)["statusCode"] == 400
    assert invoke("/api/boards", mode=mode, method="HEAD")["body"] == ""


def test_version_remains_pinned(index):
    path, publication = index
    cursor = json.loads(content(invoke("/api/boards", limit=1)))["next_cursor"]
    archive = path.parent / "versions" / f'{publication["version"]}.json'
    archive.parent.mkdir()
    archive.write_text(path.read_text())
    path.write_text(json.dumps({**publication, "version": "new-publication"}))
    page = json.loads(content(invoke("/api/boards", cursor=cursor)))
    assert page["version"] == publication["version"]
    archive.unlink()
    assert invoke("/api/boards", cursor=cursor)["statusCode"] == 409


@pytest.mark.parametrize("query,code", [
    ({"topic": "bad"}, 422), ({"mode": "bad"}, 422),
    ({"limit": "bad"}, 422), ({"limit": 0}, 422), ({"limit": 101}, 422),
    ({"cursor": "%" * 513}, 422), ({"cursor": "@%%%@"}, 400),
])
def test_invalid_query(index, query, code):
    response = invoke("/api/boards", **query)
    assert response["statusCode"] == code
    assert response["headers"]["cache-control"] == "no-store"
    assert response["headers"]["x-frame-options"] == "DENY"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/static/../web.py", "/missing"])
def test_internal_paths_are_unavailable(path):
    assert invoke(path)["statusCode"] == 404


@pytest.mark.parametrize("method", ["OPTIONS", "POST", "PUT", "PATCH", "DELETE"])
def test_rejects_non_read_methods(method):
    response = invoke("/", method=method)
    assert response["statusCode"] == 405
    assert response["headers"]["allow"] == "GET, HEAD"
    assert response["headers"]["content-security-policy"]


def test_expiry(monkeypatch, index):
    monkeypatch.setattr(radar_lambda, "EXPIRES_AT", datetime(2000, 1, 1, tzinfo=UTC))
    monkeypatch.setattr(web, "_index", lambda: pytest.fail("Expired requests must bypass DynamoDB."))
    for path in ("/", "/api/status", "/api/boards", "/static/radar.js", "/health"):
        assert invoke(path)["statusCode"] == 410
        head = invoke(path, method="HEAD")
        assert head["statusCode"] == 410
        assert head["body"] == ""
        assert head["headers"]["cache-control"] == "no-store"
