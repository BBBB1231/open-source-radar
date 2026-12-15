"""Exercise the read-only API, public metadata and version-pinned pagination."""

import json

import boto3
from boto3.dynamodb.types import TypeSerializer
from botocore.stub import Stubber
from fastapi.testclient import TestClient

from radar import web


def repository(repo_id):
    return {
        "repo_id": str(repo_id),
        "full_name": f"example/repo-{repo_id}",
        "url": f"https://github.com/example/repo-{repo_id}",
        "score": None,
        "score_label": "Newly discovered",
    }


def published_index(version="run-1"):
    return {
        "version": version,
        "generated_at": "2026-12-14T00:00:00Z",
        "topics": [{"id": "all", "label": "All repositories"}],
        "boards": {"all:discovery": [repository(25), repository(71), repository(19)]},
        "provenance": {"discovery": {"source": "GitHub REST API"}},
    }


def local_client(monkeypatch, tmp_path):
    path = tmp_path / "index.json"
    monkeypatch.delenv("RADAR_TABLE", raising=False)
    monkeypatch.setenv("RADAR_INDEX_PATH", str(path))
    return TestClient(web.app), path


def test_empty_index_and_static_entry_point(monkeypatch, tmp_path):
    client, path = local_client(monkeypatch, tmp_path)

    assert client.get("/health").json() == {"status": "ok"}
    home = client.get("/")
    assert home.status_code == 200
    assert "Open-Source Radar" in home.text
    assert client.get("/static/radar.js").status_code == 200
    assert client.get("/static/radar.css").status_code == 200
    assert client.get("/api/status").json()["ready"] is False
    board = client.get("/api/boards").json()
    assert board["items"] == []
    assert board["version"] is None
    assert board["next_cursor"] is None

    path.write_text("not a valid index", encoding="utf-8")
    assert client.get("/api/status").status_code == 503
    assert client.get("/api/boards").status_code == 503


def test_local_pagination_and_validation(monkeypatch, tmp_path):
    client, path = local_client(monkeypatch, tmp_path)
    path.write_text(json.dumps(published_index()), encoding="utf-8")

    status = client.get("/api/status").json()
    assert status["ready"] is True
    assert status["source"] == "local"

    first = client.get("/api/boards", params={"limit": 1}).json()
    assert first["items"] == [repository(25)]
    assert first["version"] == status["version"]
    assert first["items"][0]["score"] is None
    assert first["provenance"]["discovery"]["source"] == "GitHub REST API"

    cursor = first["next_cursor"]
    second = client.get("/api/boards", params={"limit": 2, "cursor": cursor}).json()
    assert second["items"] == [repository(71), repository(19)]
    assert second["next_cursor"] is None

    for params in (
        {"topic": "unknown"}, {"mode": "unknown"}, {"limit": 0}, {"limit": 101},
        {"cursor": "x" * 513},
    ):
        assert client.get("/api/boards", params=params).status_code == 422
    for params in (
        {"cursor": "not a cursor"}, {"cursor": ""}, {"cursor": cursor, "topic": "rag"},
        {"cursor": cursor, "mode": "historical"},
    ):
        assert client.get("/api/boards", params=params).status_code == 400

    # Switch the active version between page requests, then remove the old one to exercise
    # both pinned continuation and the explicit expired-cursor response.
    versions = path.parent / "versions"
    versions.mkdir()
    archived = versions / "run-1.json"
    archived.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    path.write_text(json.dumps(published_index("run-2")), encoding="utf-8")
    pinned = client.get("/api/boards", params={"cursor": cursor}).json()
    assert pinned["items"] == [repository(71), repository(19)]
    assert pinned["version"] == "run-1"
    archived.unlink()
    expired = client.get("/api/boards", params={"cursor": cursor})
    assert expired.status_code == 409
    assert client.get("/api/boards").json()["version"] == "run-2"


def test_public_provenance_excludes_internal_metadata(monkeypatch, tmp_path):
    client, path = local_client(monkeypatch, tmp_path)
    index = published_index()
    public = {
        "discovery": {
            "source": "GitHub REST API", "collected_at": "2026-12-14T00:00:00Z",
            "complete": True, "tracked_repositories": 3, "coverage": "Bounded sample",
            "exhaustive": False, "max_repos": 120, "baseline_days": 7,
        },
        "historical": {
            "source": "GH Archive", "start_date": "2023-02-01", "end_date": "2023-02-08",
            "target_date": "2023-02-08", "raw_bytes": 2_000_000_000, "raw_files": 192,
            "event_rows": 12_000, "coverage_complete": True,
        },
    }
    # Plant recognizable internal text so a leaked operational field is observable.
    sentinel = "private-provenance-sentinel"
    index["provenance"] = {
        "discovery": {**public["discovery"], "refresh": {"errors": [sentinel]}},
        "historical": {
            **public["historical"], "query_id": sentinel, "coverage_query_id": sentinel,
            "sql": sentinel, "query_engine": sentinel,
        },
        "internal": {"bucket_id": sentinel},
    }
    path.write_text(json.dumps(index), encoding="utf-8")
    endpoints = ("/api/status", "/api/boards?mode=historical")
    for endpoint in endpoints:
        response = client.get(endpoint)
        assert response.status_code == 200
        assert response.json()["provenance"] == public
        assert sentinel not in response.text

    local_engine = "DuckDB local validation; not an AWS query"
    index["provenance"]["historical"] = {**public["historical"], "query_engine": local_engine}
    public["historical"]["query_engine"] = local_engine
    path.write_text(json.dumps(index), encoding="utf-8")
    for endpoint in endpoints:
        assert client.get(endpoint).json()["provenance"] == public


def test_dynamo_reads_use_consistent_queries_and_pin_version(monkeypatch):
    monkeypatch.setenv("RADAR_TABLE", "ranking")
    client = boto3.client(
        "dynamodb", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
    )
    monkeypatch.setattr(web, "_dynamo_client", lambda _region: client)
    serializer = TypeSerializer()

    def encoded(**item):
        return {key: serializer.serialize(value) for key, value in item.items()}

    def pointer(stub, version):
        stub.add_response(
            "get_item",
            {"Item": encoded(pk="control", sk="active", version=version)},
            {
                "TableName": "ranking",
                "Key": encoded(pk="control", sk="active"),
                "ConsistentRead": True,
            },
        )

    def query(stub, rows, after=None):
        pk = "v#run-1#t#all#m#discovery"
        params = {
            "TableName": "ranking",
            "KeyConditionExpression": "pk = :pk",
            "ExpressionAttributeValues": encoded(**{":pk": pk}),
            "ConsistentRead": True,
            "Limit": 2,
        }
        if after:
            params["ExclusiveStartKey"] = encoded(pk=pk, sk=after)
        stub.add_response(
            "query",
            {"Items": [encoded(pk=pk, sk=str(rank).zfill(8) + "#" + str(identifier), **repository(identifier))
                       for rank, identifier in rows]},
            params,
        )

    with Stubber(client) as stub:
        pointer(stub, "run-1")
        query(stub, [(1, 25), (2, 71)])
        # Publish a new active version after the first page and resume after the returned row.
        pointer(stub, "run-2")
        stub.add_response(
            "get_item",
            {"Item": encoded(pk="version", sk="run-1", version="run-1", generated_at="2026-12-14T00:00:00Z")},
            {"TableName": "ranking", "Key": encoded(pk="version", sk="run-1"), "ConsistentRead": True},
        )
        query(stub, [(2, 71)], after="00000001#25")

        api = TestClient(web.app)
        first = api.get("/api/boards?limit=1").json()
        assert first["items"] == [repository(25)]
        second = api.get("/api/boards", params={"limit": 1, "cursor": first["next_cursor"]}).json()
        assert second["version"] == "run-1"
        assert second["generated_at"] == "2026-12-14T00:00:00Z"
        assert second["items"] == [repository(71)]
        assert second["next_cursor"] is None
        stub.assert_no_pending_responses()
