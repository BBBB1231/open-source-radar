"""Check publication readiness, telemetry isolation and public verification verdicts."""

import asyncio
import importlib.util
import subprocess
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from radar import jobs, web


path = Path(__file__).resolve().parents[1] / "infra" / "verify-public.py"
spec = importlib.util.spec_from_file_location("verify_public", path)
verify_public = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify_public)


@pytest.mark.parametrize("boards, ready", [
    ({"discovery"}, False), ({"historical"}, False), ({"discovery", "historical"}, True),
])
def test_dynamo_requires_both_boards_from_same_version(monkeypatch, boards, ready):
    index = web.DynamoIndex("table", "us-east-1")
    def page(metadata, topic, mode, limit):
        assert metadata == {"version": "published"} and topic == "all" and limit == 1
        return ([{"repo_id": "1"}] if mode in boards else [], None)
    monkeypatch.setattr(index, "page", page)
    assert index.has_data({"version": "published"}) is ready


@pytest.mark.parametrize("publish_failed", [False, True])
# Monitoring fails independently of the pipeline. Both original success and original
# failure must survive a broken telemetry call.
def test_metric_outage_preserves_publication_outcome(monkeypatch, tmp_path, caplog, publish_failed):
    monkeypatch.setenv("RADAR_DATA", str(tmp_path))
    metric_names = []

    def send(**params):
        metric_names.append(params["MetricData"][0]["MetricName"])
        raise RuntimeError("simulated monitoring outage")

    cloudwatch = Mock(put_metric_data=send)
    monkeypatch.setattr(jobs.boto3, "client", lambda name: cloudwatch)
    failure = subprocess.CalledProcessError(1, ["publish"])
    run = Mock(side_effect=[None, failure if publish_failed else None])
    monkeypatch.setattr(jobs.subprocess, "run", run)
    if publish_failed:
        with pytest.raises(subprocess.CalledProcessError) as error:
            jobs.main()
        assert error.value is failure
        assert metric_names == ["JobFailure"]
    else:
        jobs.main()
        assert metric_names == ["CollectionSuccess", "JobDuration"]
        assert "RADAR_JOB_FAILED" not in caplog.text
    assert "CloudWatch metric delivery failed" in caplog.text


def status_document():
    return {"ready": True, "status": "ready", "source": "dynamodb", "version": "v1", "provenance": {
        "historical": {"source": "GH Archive", "start_date": "2023-02-01", "target_date": "2023-02-08",
                       "end_date": "2023-02-08", "coverage_complete": True, "raw_files": 192,
                       "raw_bytes": 1_000_000_001, "event_rows": 1000},
        "discovery": {"source": "GitHub REST API", "complete": True, "tracked_repositories": 120,
                      "collected_at": "2026-12-14T20:00:00Z"}}}


def mock_origin(monkeypatch, status):
    origin = "https://radar.invalid"
    def reply(request):
        if request.url.scheme == "http":
            return httpx.Response(308, headers={"location": origin + "/health"})
        if request.method == "POST":
            return httpx.Response(403)
        if request.url.path == "/api/boards":
            params = request.url.params
            if params.get("mode") == "invalid" or params.get("topic") == "invalid" or params.get("limit") == "101":
                return httpx.Response(422)
            items = [{"repo_id": "1"}] if status["ready"] else []
            return httpx.Response(200, json={"items": items, "version": status["version"], "next_cursor": None})
        return httpx.Response(200, headers={"x-content-type-options": "nosniff", "x-frame-options": "DENY"},
                              json=status if request.url.path == "/api/status" else {})
    real_client = httpx.AsyncClient
    monkeypatch.setattr(verify_public.httpx, "AsyncClient", lambda **kw: real_client(
        **kw, transport=httpx.MockTransport(reply)))
    monkeypatch.setattr(verify_public, "check_certificate", lambda origin, report: None)
    return origin


# A valid HTTP response and a reachable origin can still serve an unpublished index.
def test_empty_transport_is_distinct_from_data_acceptance(monkeypatch):
    status = {"source": "dynamodb", "ready": False, "status": "empty", "version": None}
    origin = mock_origin(monkeypatch, status)
    pending = asyncio.run(verify_public.verify(origin, True, 0))
    assert pending["verdicts"] == {"transport": "passed", "data": "pending", "load": "not_requested"}
    strict = asyncio.run(verify_public.verify(origin, False, 0))
    assert strict["verdicts"]["data"] == "failed"


def test_incomplete_archive_fails_even_with_working_board(monkeypatch):
    status = status_document()
    # Omit one hour while keeping the mocked board readable.
    status["provenance"]["historical"]["raw_files"] = 191
    origin = mock_origin(monkeypatch, status)
    report = asyncio.run(verify_public.verify(origin, True, 0))
    assert report["verdicts"]["data"] == "failed"


# Exactly one second fails the strict latency limit, and fast rejections still count as errors.
@pytest.mark.parametrize("seconds, http_status, expected", [(0.5, 200, "passed"), (1, 200, "failed"), (0.1, 429, "failed")])
def test_benchmark_verdict_preserves_samples(monkeypatch, seconds, http_status, expected):
    origin = mock_origin(monkeypatch, status_document())
    async def group(_origin):
        return [{"seconds": seconds, "status": http_status, "rows": int(http_status == 200)} for _ in range(6)]
    monkeypatch.setattr(verify_public, "measure_user", group)
    report = asyncio.run(verify_public.verify(origin, False, 10))
    assert report["verdicts"] == {"transport": "passed", "data": "passed", "load": expected}
    assert len(report["latency"]["samples"]) == 60
    assert report["latency"]["errors"] == (60 if http_status == 429 else 0)


def test_non_json_and_network_failure_are_counted():
    def reply(request):
        if request.url.path == "/api/boards" and not reply.used:
            reply.used = True
            return httpx.Response(429, text="<html>Too Many Requests</html>")
        raise httpx.ConnectError("simulated connection failure", request=request)
    reply.used = False
    async def run():
        async with httpx.AsyncClient(base_url="https://radar.invalid", transport=httpx.MockTransport(reply)) as client:
            return [await verify_public.measure_request(client) for _ in range(2)]
    rejected, disconnected = asyncio.run(run())
    assert rejected["status"] == 429 and rejected["rows"] == 0
    assert disconnected["status"] is None and disconnected["error"] == "ConnectError"
