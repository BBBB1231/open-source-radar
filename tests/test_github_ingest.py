"""Cover bounded discovery sampling, quality exclusions and observed net-star baselines."""

from datetime import UTC, datetime, timedelta
import sys

import httpx
import pytest

from radar import aws_pipeline, cli, github_ingest as github


NOW = datetime(2026, 12, 14, 18, tzinfo=UTC)


def repo(repo_id, stars, *, topics=("mcp",), age=45, pushed=1, **fields):
    return {
        "id": repo_id,
        "full_name": f"example/project-{repo_id}",
        "html_url": f"https://github.com/example/project-{repo_id}",
        "description": "MCP server that exposes dataset metadata and schema inspection.",
        "language": "Python",
        "license": {"spdx_id": "MIT"},
        "topics": list(topics),
        "stargazers_count": stars,
        "created_at": (NOW - timedelta(days=age)).isoformat(),
        "pushed_at": (NOW - timedelta(days=pushed)).isoformat(),
        **fields,
    }


def snapshot(when, repositories, *, complete=True):
    return {"collected_at": when.isoformat(), "complete": complete, "repositories": repositories}


def search(items, *, total=None, incomplete=False):
    return httpx.Response(200, json={
        "total_count": len(items) if total is None else total,
        "incomplete_results": incomplete,
        "items": items,
    })


def mock_client(monkeypatch, handler):
    client = httpx.Client
    monkeypatch.setattr(github.httpx, "Client", lambda **options: client(
        **options, transport=httpx.MockTransport(handler),
    ))


def test_collection_deduplicates_and_records_bounded_sample(monkeypatch, tmp_path):
    def handler(request):
        assert request.headers["X-GitHub-Api-Version"] == github.API_VERSION
        assert request.headers["Authorization"] == "Bearer test-only-token"
        assert request.url.path == "/search/repositories"
        assert all(part in request.url.params["q"] for part in (
            "is:public", "fork:false", "archived:false", "pushed:>=2026-11-14", "stars:<5000",
        ))
        return search([repo(1, 5), repo(2, 20, disabled=True)], total=1800)

    monkeypatch.setattr(github, "_utcnow", lambda: NOW)
    mock_client(monkeypatch, handler)
    result = github.collect_snapshot(tmp_path, max_repos=1, token="test-only-token")

    assert result["complete"] is True
    assert len(result["queries"]) == 8
    assert all(query["sampled"] and query["total_count"] == 1800 for query in result["queries"])
    assert [record["id"] for record in result["repositories"]] == [1]
    assert result["provenance"]["exhaustive"] is False
    assert result["provenance"]["quality_policy_version"] == github.QUALITY_POLICY_VERSION
    assert github.load_snapshot_history(tmp_path) == [result]
    path, = tmp_path.iterdir()
    assert "test-only-token" not in path.read_text(encoding="utf-8")
    row, = github.build_discovery_boards(result, [])["all:discovery"]
    assert row["score"] is None
    assert row["score_label"] == "Newly discovered"


def test_query_paginates_only_the_declared_sample():
    pages = []

    def handler(request):
        page = int(request.url.params["page"])
        pages.append(page)
        return search([repo(repo_id, 1) for repo_id in range(100 * (page - 1) + 1, 100 * page + 1)], total=1400)

    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler)) as client:
        records, detail = github._sample_query(github._GitHubAPI(client), "topic:rag", 104)

    assert pages == [1, 2]
    assert records[-1]["id"] == 104
    assert len(records) == 104
    assert detail["complete"] and detail["sampled"]


def test_default_collection_samples_one_page_of_100_for_each_stratum(monkeypatch, tmp_path):
    requests = []

    def handler(request):
        requests.append((request.url.params["per_page"], request.url.params["page"]))
        return search([repo(1, 0)])

    monkeypatch.setattr(github, "_utcnow", lambda: NOW)
    mock_client(monkeypatch, handler)
    result = github.collect_snapshot(tmp_path)

    assert result["complete"] is True
    assert requests == [("100", "1")] * 8
    row, = github.build_discovery_boards(result, [])["all:discovery"]
    assert row["stars"] == 0


# A changing search result must not sever the longitudinal series for a known numeric ID.
def test_previously_tracked_id_is_refreshed_outside_search_window(monkeypatch, tmp_path):
    prior_time = NOW - timedelta(days=9)
    previous = snapshot(prior_time, [repo(123, 5, pushed=35)])
    github._write_snapshot(tmp_path, previous, prior_time)
    lookups = []

    def handler(request):
        if request.url.path == "/search/repositories":
            return search([])
        lookups.append(request.url.path)
        return httpx.Response(200, json=repo(123, 8, pushed=35, full_name="transferred/renamed"))

    monkeypatch.setattr(github, "_utcnow", lambda: NOW)
    mock_client(monkeypatch, handler)
    result = github.collect_snapshot(tmp_path)

    assert result["complete"] is True
    assert lookups == ["/repositories/123"]
    tracked, = result["repositories"]
    assert tracked["full_name"] == "transferred/renamed"
    assert tracked["stargazers_count"] == 8
    assert github.build_discovery_boards(result, [previous])["all:discovery"] == []


def test_collection_prunes_previous_quality_exclusions_and_records_reason_counts(monkeypatch, tmp_path):
    earlier = NOW - timedelta(days=9)
    github._write_snapshot(tmp_path, snapshot(earlier, [repo(4, 5, language=None), repo(5, 8, pushed=35)]), earlier)
    lookups = []

    def handler(request):
        if request.url.path == "/search/repositories":
            return search([repo(1, 2, topics=("mcp", "rag")), repo(2, 7, license=None), repo(3, 9, description="  ")])
        lookups.append(request.url.path)
        return httpx.Response(200, json=repo(5, 10, pushed=35))

    monkeypatch.setattr(github, "_utcnow", lambda: NOW)
    mock_client(monkeypatch, handler)
    result = github.collect_snapshot(tmp_path)
    provenance = result["provenance"]

    assert result["complete"] is True
    assert lookups == ["/repositories/5"]
    assert {record["id"] for record in result["repositories"]} == {1, 5}
    assert next(record for record in result["repositories"] if record["id"] == 1)["topics"] == ["mcp", "rag"]
    assert provenance["sampled_unique_repositories"] == 3
    assert provenance["eligible_sampled_repositories"] == 1
    assert provenance["quality_excluded_sampled_repositories"] == 2
    assert provenance["quality_exclusion_reasons"] == {
        "missing_usable_spdx_metadata": 1, "missing_description": 1, "no_corroborated_topic": 1,
    }
    assert provenance["prior_repositories_pruned"] == 1
    assert provenance["quality_topic_counts"] == {"all": 1, "mcp": 1, "rag": 0, "ai-agents": 0, "developer-tools": 0}


def test_rate_handling_respects_retry_after_and_defers_long_reset(monkeypatch):
    retries = []
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/search/repositories":
            if len(calls) == 1:
                return httpx.Response(429, headers={"Retry-After": "3"})
            return search([])
        return httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "160"})

    monkeypatch.setattr(github.time, "sleep", retries.append)
    monkeypatch.setattr(github.time, "time", lambda: 100)
    with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler)) as client:
        api = github._GitHubAPI(client)
        assert api.get("/search/repositories", search=True)["total_count"] == 0
        with pytest.raises(github._APIError, match="rate limit"):
            api.get("/repositories/1")
        with pytest.raises(github._APIError, match="postponed"):
            api.get("/repositories/2")

    assert retries == [3]
    assert calls == ["/search/repositories", "/search/repositories", "/repositories/1"]


# Persist the failed collection for inspection while marking it unusable as a complete snapshot.
def test_incomplete_search_marks_persisted_snapshot_incomplete(monkeypatch, tmp_path):
    calls = []

    def handler(request):
        if "topic:rag" in request.url.params["q"]:
            calls.append(request.url.params["q"])
            return search([], incomplete=True)
        return search([repo(1, 30)])

    monkeypatch.setattr(github, "_utcnow", lambda: NOW)
    monkeypatch.setattr(github.time, "sleep", lambda _delay: None)
    mock_client(monkeypatch, handler)
    result = github.collect_snapshot(tmp_path)
    earlier = snapshot(NOW - timedelta(days=8), [repo(1, 10)])

    assert len(calls) == 6
    assert result["complete"] is False
    assert sum(not query["complete"] for query in result["queries"]) == 2
    assert github.load_snapshot_history(tmp_path) == [result]
    row, = github.build_discovery_boards(result, [earlier])["all:discovery"]
    assert row["score"] is None
    assert row["score_label"] == "Snapshot incomplete"


# Different observation spans and topic membership exercise both the rate denominator
# and the board-specific percentile; comparing raw changes would change these ranks.
def test_scores_use_net_daily_change_and_complete_baselines_per_topic():
    history = [
        snapshot(NOW - timedelta(days=9), [repo(1, 10), repo(2, 90), repo(3, 12), repo(4, 12)]),
        snapshot(NOW - timedelta(days=8), [repo(5, 2), repo(1, 999)], complete=False),
        snapshot(NOW - timedelta(days=6), [repo(1, 27), repo(5, 20)]),
    ]
    current = snapshot(NOW, [
        repo(1, 28, full_name="new-owner/renamed"),
        repo(2, 99, topics=("rag", "mcp"), description="MCP server for RAG document retrieval."),
        repo(3, 8, age=100),
        repo(4, 12),
        repo(5, 300),
        repo(6, 5000),
        repo(7, 1, private=True),
        repo(8, 200, pushed=31),
    ])

    boards = github.build_discovery_boards(current, history)
    rows = {row["repo_id"]: row for row in boards["mcp:discovery"]}
    assert set(rows) == {"1", "2", "3", "4", "5"}
    assert rows["1"]["full_name"] == "new-owner/renamed"
    assert rows["1"]["signals"]["observed_days"] == 9
    assert rows["1"]["signals"]["stars_per_day"] == 2
    assert rows["1"]["signals"]["growth_percentile"] == 1
    assert rows["2"]["signals"]["growth_percentile"] == 0.5
    assert boards["rag:discovery"][0]["signals"]["growth_percentile"] == 1
    assert rows["3"]["signals"]["net_stars"] == -4
    assert rows["3"]["signals"]["growth_percentile"] == 0
    assert rows["3"]["signals"]["discovery_stage"] == "emerging"
    assert rows["4"]["signals"]["growth_percentile"] == 0
    assert rows["5"]["score"] is None
    assert boards["all:discovery"][-1]["repo_id"] == "5"


@pytest.mark.parametrize("field", [
    {"description": None}, {"description": " "}, {"language": None}, {"language": " "},
    {"license": None}, {"license": {}}, {"license": {"spdx_id": "NOASSERTION"}},
])
def test_uncertain_quality_metadata_excludes_discovery_rows(field):
    valid = repo(1, 0, description="Minimal MCP server for sample data.")
    current = snapshot(NOW, [valid, repo(2, 40, **field)])
    boards = github.build_discovery_boards(current, [])

    assert [row["repo_id"] for row in boards["all:discovery"]] == ["1"]
    assert [row["repo_id"] for row in boards["mcp:discovery"]] == ["1"]


def test_only_original_corroborated_topics_are_displayed():
    mixed = repo(1, 10, topics=("ai-agents", "developer-tools", "mcp", "documentation"),
                 description="An MCP server exposing municipal weather data.")
    current = snapshot(NOW, [
        mixed,
        repo(2, 200, topics=("ai-agents",), description="A one-line alarm bounty. Built by an AI agent."),
        repo(3, 30, topics=("developer-tools",), description="A desktop deployment pipeline for the sales team."),
        repo(4, 40, topics=("rag",), full_name="rag-labs/untitled", description="Recipe database."),
        repo(5, 0, topics=("rag",), description="一个檢索增強工具。"),
        repo(6, 0, topics=("developer-tools",), description="A CLI for testing and formatting Markdown."),
        repo(7, 0, topics=("ai-agents",), description="An agentic workflow for checking citations. Built by an AI agent."),
        repo(8, 3, topics=("documentation",), description="An MCP server with no matching discovery tag."),
        repo(9, 4, topics=("ai-agents",), full_name="example/user-agent-normalizer", description="Normalizes HTTP User-Agent strings."),
        repo(10, 3, topics=("ai-agents",), description="A photo gallery built with an AI agent."),
    ])

    boards = github.build_discovery_boards(current, [])
    assert {row["repo_id"] for row in boards["all:discovery"]} == {"1", "5", "6", "7"}
    assert [row["repo_id"] for row in boards["ai-agents:discovery"]] == ["7"]
    assert [row["repo_id"] for row in boards["rag:discovery"]] == ["5"]
    assert [row["repo_id"] for row in boards["developer-tools:discovery"]] == ["6"]
    row, = boards["mcp:discovery"]
    assert row["topics"] == ["mcp"]
    assert mixed["topics"] == ["ai-agents", "developer-tools", "mcp", "documentation"]


@pytest.mark.parametrize(("problem", "message"), [
    ("corrupt_json", "Latest GitHub snapshot is invalid"),
    ("outdated_policy", "current quality policy"),
    ("invalid_metadata", "invalid repository metadata"),
])
def test_aws_publication_rejects_invalid_latest_snapshot(monkeypatch, tmp_path, problem, message):
    folder = tmp_path / "snapshots"
    older_time = NOW - timedelta(days=1)
    older = snapshot(older_time, [repo(1, 3)])
    older["provenance"] = {"quality_policy_version": github.QUALITY_POLICY_VERSION}
    github._write_snapshot(folder, older, older_time)

    if problem == "corrupt_json":
        (folder / NOW.strftime(github._SNAPSHOT_NAME_FORMAT)).write_text('{"complete":', encoding="utf-8")
    else:
        latest = snapshot(NOW, [repo(1, 5, license=None)] if problem == "invalid_metadata" else [repo(1, 5)])
        latest["provenance"] = older["provenance"] if problem == "invalid_metadata" else {}
        github._write_snapshot(folder, latest, NOW)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("Invalid discovery data reached index creation or AWS publication")

    monkeypatch.setattr(aws_pipeline, "new_index", unexpected)
    monkeypatch.setattr(aws_pipeline, "publish_dynamo", unexpected)
    monkeypatch.setattr(sys, "argv", ["radar", "--data", str(tmp_path), "publish", "--table", "test-table"])

    with pytest.raises(SystemExit, match=message):
        cli.main()

    assert not (tmp_path / "index.json").exists()


def test_publication_hold_preserves_active_index(monkeypatch, tmp_path):
    (tmp_path / "publish-hold").touch()
    index_path = tmp_path / "index.json"
    index_path.write_text('{"version":"previous"}', encoding="utf-8")

    def unexpected(*_args, **_kwargs):
        raise AssertionError("A publication hold should bypass the publisher")

    monkeypatch.setattr(aws_pipeline, "publish_dynamo", unexpected)
    monkeypatch.setattr(sys, "argv", ["radar", "--data", str(tmp_path), "publish", "--table", "test-table"])

    with pytest.raises(SystemExit, match="Publication temporarily held for validation"):
        cli.main()

    assert index_path.read_text(encoding="utf-8") == '{"version":"previous"}'
