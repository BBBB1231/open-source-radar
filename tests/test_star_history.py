"""Verify quota handling, weekly aggregate provenance and the rank served by the API."""

import json
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from radar import star_history, web

AT = datetime(2026, 12, 14, 22, tzinfo=UTC)
CURRENT = 1797120000
WEEK = CURRENT - 604800


def source(tmp_path):
    repos = [{"id": i, "full_name": f"sample/rag-{i}", "topics": ["rag"], "description": "RAG",
              "created_at": "2026-10-01T00:00:00Z", "html_url": f"https://github.com/sample/rag-{i}"}
             for i in range(1, 5)]
    # GitHub can return zero-filled buckets predating repository creation. This row
    # must be withheld, while a mature repository with an observed zero remains ranked.
    repos[-1]["created_at"] = "2026-12-11T01:00:00Z"
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({"complete": True, "repositories": repos,
                                "collected_at": "2026-12-14T20:00:00Z"}))
    return path


def collect(path, remaining=56, override=None):
    def answer(req):
        if req.url.path == "/rate_limit":
            return httpx.Response(200, json={"resources": {"core": {"remaining": remaining}}})
        assert req.headers["x-github-api-version"] == "2026-03-10"
        assert req.url.params == {"page": "1", "per_page": "3"} or str(req.url.params) == "page=1&per_page=3"
        repo = int(req.url.path.split("/")[3].split("-")[1])
        if override:
            return override(repo)
        # Give the in-progress week a higher total to expose accidental use in ranking.
        total = 0 if repo == 1 else repo
        return httpx.Response(200, headers={"x-ratelimit-remaining": "51"}, json=[
            {"week": CURRENT, "days": [9] * 7, "total": 63},
            {"week": WEEK, "days": [total, 0, 0, 0, 0, 0, 0], "total": total}])
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        return star_history.collect(path, client, limit=4, clock=lambda: AT)


def test_weekly_board_excludes_current_week_and_new_repo_and_keeps_measured_zero(tmp_path, monkeypatch):
    path = source(tmp_path)
    result = collect(path)
    boards, provenance = star_history.weekly_boards(path, result)
    rows = boards["all:weekly"]
    assert [r["score"] for r in rows] == [3, 2, 0]
    assert boards["rag:weekly"] == rows
    assert all("net_stars" not in r["signals"] for r in rows)
    assert result["coverage"] == {"cohort": 4, "selected": 4, "attempted": 4, "scored": 3}
    assert {r["status"] for r in result["records"]} == {"scored", "insufficient_repository_age"}
    assert provenance["provider_week"] == WEEK
    public = tmp_path / "index.json"
    public.write_text(json.dumps({"version": "test", "boards": boards, "provenance": {"weekly": provenance}}))
    monkeypatch.delenv("RADAR_TABLE", raising=False)
    monkeypatch.setenv("RADAR_INDEX_PATH", str(public))
    data = TestClient(web.app).get("/api/boards?mode=weekly&topic=rag&limit=2").json()
    assert [r["score"] for r in data["items"]] == [3, 2]
    assert data["provenance"]["weekly"]["scored"] == 3 and data["next_cursor"]


@pytest.mark.parametrize("field", ["source_snapshot_sha256", "coverage", "retained_stars", "id",
                                  "topic", "week", "aggregate", "name", "http_status"])
def test_rejects_invalid_publication_inputs(tmp_path, field):
    path = source(tmp_path)
    result = collect(path)
    row = next(r for r in result["records"] if r["status"] == "scored")
    if field == "source_snapshot_sha256":
        # Whitespace leaves the parsed snapshot unchanged but invalidates the byte digest.
        path.write_bytes(path.read_bytes() + b" ")
    elif field == "coverage":
        result["coverage"]["scored"] += 1
    elif field == "id":
        row["id"] = 99
    elif field == "week":
        result["provider_week"] = CURRENT
    elif field == "aggregate":
        row["provider_weeks"][1]["total"] += 1
    elif field == "topic":
        row["topics"] = []
    elif field == "name":
        row["full_name"] = "other/name"
    else:
        row[field] = 404
    with pytest.raises(ValueError):
        star_history.weekly_boards(path, result)


def test_reserves_calls_and_never_turns_http_failure_into_zero(tmp_path):
    path = source(tmp_path)
    # Six remaining core calls leave exactly one lookup after the five-call reserve.
    quota = collect(path, remaining=6)
    assert quota["coverage"]["attempted"] == 1
    assert quota["stop_reason"] == "quota_reserve"
    denial = collect(path, override=lambda repo: httpx.Response(403, json={"message": "limited"}))
    assert denial["coverage"]["attempted"] == 1 and denial["coverage"]["scored"] == 0
    assert denial["stop_reason"] == "provider_limit_or_denial"
    assert all(r["retained_stars"] is None for r in denial["records"])
    with pytest.raises(ValueError):
        star_history.weekly_boards(path, denial)


def test_rejects_bad_length_boolean_and_inconsistent_weeks(tmp_path):
    path = source(tmp_path)
    # Require seven integer counts whose sum agrees with the provider total.
    for counts in ([0] * 6, [False] * 7, [4] * 7):
        result = collect(path, override=lambda repo: httpx.Response(200, headers={"x-ratelimit-remaining": "40"},
                         json=[{"week": WEEK, "days": counts, "total": 0}]))
        assert result["coverage"]["scored"] == 0
        assert {r["status"] for r in result["records"]} == {"invalid_response"}
