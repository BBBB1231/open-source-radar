"""Collect public GitHub snapshots and rank discovery from observed counts."""

from __future__ import annotations

import bisect
import json
import math
import os
import re
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from .common import atomic_json


TOPICS = ("ai-agents", "rag", "mcp", "developer-tools")
QUALITY_POLICY_VERSION = "licensed-topics-v1"
QUALITY_POLICY_NOTE = (
    "Discovery requires a description, detected language, usable GitHub SPDX identifier, and corroboration "
    "of each displayed topic in the repository name or description. Metadata heuristics can miss relevant "
    "projects and do not establish license compliance or vet security."
)
API_VERSION = "2022-11-28"
PUSH_WINDOW = timedelta(days=30)
NEW_WINDOW = timedelta(days=90)
MIN_OBSERVED_SPAN = timedelta(days=7)
STAR_LIMIT = 5000
SECONDS_PER_DAY = 86_400
_SNAPSHOT_NAME_FORMAT = "%Y%m%dT%H%M%S%fZ.json"
_MAX_CANDIDATES_PER_QUERY = 100
_AUTHORSHIP = re.compile(
    r"\b(?:built|created|developed|generated|implemented|made|written)\s+"
    r"(?:(?:entirely|solely)\s+)?(?:by|with|using|via)\s+(?:(?:an?|the)\s+)?"
    r"(?:AI[-\s]+)?(?:coding[-\s]+)?agents?\b",
    re.IGNORECASE,
)
_USER_AGENT = re.compile(r"\buser[\s-]*agents?\b", re.IGNORECASE)
_TOPIC_EVIDENCE = {
    "ai-agents": re.compile(r"\b(?:agents?|agentic|autonomous[\s-]+AI)\b", re.IGNORECASE),
    "rag": re.compile(r"\b(?:RAG|retrieval[\s-]+augmented)\b|检索增强|檢索增強", re.IGNORECASE),
    "mcp": re.compile(r"\b(?:MCP|model[\s-]+context[\s-]+protocol)\b", re.IGNORECASE),
    "developer-tools": re.compile(
        r"\b(?:CLI|command[\s-]+line|SDKs?|APIs?|compilers?|linters?|formatters?|testing|"
        r"test[\s-]+(?:automation|runner|suite)|CI|continuous[\s-]+integration|coding|developers?|"
        r"debug(?:ger|gers|ging)?|package[\s-]+managers?|toolchains?|"
        r"(?:code|source|text)[\s-]+editors?|librar(?:y|ies)|frameworks?|"
        r"source[\s-]+code|software[\s-]+development)\b",
        re.IGNORECASE,
    ),
}
_REPO_FIELDS = (
    "id", "full_name", "html_url", "description", "language", "topics", "stargazers_count",
    "forks_count", "open_issues_count", "license", "created_at", "pushed_at", "updated_at",
    "private", "visibility", "fork", "archived", "disabled",
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(when: datetime) -> str:
    return when.isoformat().replace("+00:00", "Z")


def _parse_time(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            result = datetime.fromisoformat(value)
            if result.tzinfo is not None:
                return result.astimezone(UTC)
        except ValueError:
            pass
    return None


def _id(repo: dict) -> str | None:
    value = repo.get("id")
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and value.isascii() and value.isdecimal() and value[0] != "0":
        return value
    return None


def _stars(repo: dict) -> int | None:
    value = repo.get("stargazers_count")
    return value if type(value) is int and value >= 0 else None


def _topics(repo: dict) -> list[str]:
    value = repo.get("topics")
    return [topic for topic in value if isinstance(topic, str)] if isinstance(value, list) else []


def _corroborated_topics(repo: dict) -> list[str]:
    full_name = repo.get("full_name")
    name = full_name.partition("/")[2] if isinstance(full_name, str) else ""
    description = repo.get("description")
    description = description if isinstance(description, str) else ""
    named_topics = _topics(repo)
    # A topic tag needs supporting evidence about the repository itself. A byline crediting
    # an AI agent says who wrote the software, rather than what the software does.
    text = _AUTHORSHIP.sub(" ", f"{re.sub(r'[._-]+', ' ', name)} {description}")
    agent_text = _USER_AGENT.sub(" ", text)
    return [topic for topic in TOPICS if topic in named_topics
            and _TOPIC_EVIDENCE[topic].search(agent_text if topic == "ai-agents" else text)]


def _quality_exclusions(repo: dict, topics: list[str] | None = None) -> list[str]:
    reasons = []
    for field in ("description", "language"):
        value = repo.get(field)
        if not isinstance(value, str) or not value.strip():
            reasons.append(f"missing_{field}")
    license = repo.get("license")
    spdx = license.get("spdx_id") if isinstance(license, dict) else None
    if not isinstance(spdx, str) or spdx.strip().upper() in {"", "NOASSERTION", "NONE"}:
        reasons.append("missing_usable_spdx_metadata")
    if not (topics if topics is not None else _corroborated_topics(repo)):
        reasons.append("no_corroborated_topic")
    return reasons


def _public_original(repo: dict) -> bool:
    return not any(repo.get(key) for key in ("private", "fork", "archived", "disabled")) and (
        repo.get("visibility", "public") == "public"
    )


def _valid_observation(repo: dict) -> bool:
    return (
        _id(repo) is not None
        and _stars(repo) is not None
        and isinstance(repo.get("full_name"), str)
        and isinstance(repo.get("html_url"), str)
        and isinstance(repo.get("topics"), list)
        and _parse_time(repo.get("created_at")) is not None
    )


def _eligible(repo: dict, as_of: datetime) -> bool:
    pushed = _parse_time(repo.get("pushed_at"))
    created = _parse_time(repo.get("created_at"))
    stars = _stars(repo)
    return (
        _public_original(repo)
        and stars is not None and stars < STAR_LIMIT
        and pushed is not None and as_of - PUSH_WINDOW <= pushed <= as_of
        and created is not None and created <= as_of
        and any(topic in TOPICS for topic in _topics(repo))
    )


def _metadata(repo: dict, observed_at: datetime) -> dict:
    return {**{key: repo[key] for key in _REPO_FIELDS if key in repo}, "observed_at": _iso(observed_at)}


class _APIError(Exception):
    pass


class _GitHubAPI:
    def __init__(self, client: httpx.Client):
        self.client = client
        self.rate_limited: set[str] = set()
        self.wait_budget = 20.0

    def _retry_delay(self, response: httpx.Response, attempt: int, limited: bool) -> float:
        retry_after = response.headers.get("retry-after")
        if retry_after is not None:
            try:
                return max(0.0, float(retry_after))
            except ValueError:
                try:
                    return max(0.0, parsedate_to_datetime(retry_after).timestamp() - time.time())
                except (TypeError, ValueError, OverflowError):
                    pass
        if response.headers.get("x-ratelimit-remaining") == "0":
            try:
                return max(0.0, float(response.headers["x-ratelimit-reset"]) - time.time())
            except (KeyError, ValueError):
                pass
        # GitHub asks clients to wait at least one minute for a secondary limit
        # without Retry-After. A run can report the limit and try next time.
        return 60.0 if limited else 2.0**attempt

    def get(self, path: str, *, params: dict | None = None, search: bool = False) -> dict | None:
        # Search and repository lookup have separate quotas. A depleted bucket stays closed
        # for this collection, while the other bucket can still record useful observations.
        bucket = "search" if search else "core"
        if bucket in self.rate_limited:
            raise _APIError("GitHub rate limit postponed the remaining requests")

        for attempt in range(3):
            limited = False
            try:
                response = self.client.get(path, params=params)
            except httpx.RequestError:
                failure = "GitHub request failed"
                delay = 2.0**attempt
            else:
                status = response.status_code
                if status == 404 and not search:
                    return None
                if response.is_success:
                    try:
                        payload = response.json()
                        if not isinstance(payload, dict):
                            raise ValueError
                    except ValueError as error:
                        raise _APIError("GitHub returned invalid JSON") from error
                    if not search or payload.get("incomplete_results") is False:
                        return payload
                    failure = "GitHub returned incomplete search results"
                    delay = 2.0**attempt
                else:
                    limited = status == 429 or status == 403 and (
                        "retry-after" in response.headers
                        or response.headers.get("x-ratelimit-remaining") == "0"
                        or "rate limit" in response.text.lower()
                    )
                    failure = "GitHub rate limit reached" if limited else f"GitHub returned HTTP {status}"
                    if not limited and status < 500:
                        raise _APIError(failure)
                    delay = self._retry_delay(response, attempt, limited)

            if attempt == 2 or delay > self.wait_budget:
                if limited:
                    self.rate_limited.add(bucket)
                raise _APIError(failure)
            self.wait_budget -= delay
            time.sleep(delay)
        raise AssertionError("request retry loop did not terminate")


def _sample_query(api: _GitHubAPI, query: str, limit: int) -> tuple[list[dict], dict]:
    records = []
    detail = {"query": query, "sort": "updated", "order": "desc", "candidate_limit": limit, "pages": 0}
    per_page = min(100, limit)
    try:
        for page in range(1, math.ceil(limit / per_page) + 1):
            payload = api.get(
                "/search/repositories",
                params={"q": query, "sort": "updated", "order": "desc", "per_page": per_page, "page": page},
                search=True,
            )
            total = payload.get("total_count")
            items = payload.get("items")
            if type(total) is not int or total < 0 or not isinstance(items, list):
                raise _APIError("GitHub returned an invalid search page")
            detail["pages"] += 1
            detail.setdefault("total_count", total)
            # Completeness applies to the declared bounded sample. A truncated page below
            # that bound must not silently turn a provider failure into a smaller valid cohort.
            target = min(detail["total_count"], limit)
            take = min(per_page, target - len(records))
            if len(items) < take or any(not isinstance(item, dict) or not _valid_observation(item) for item in items[:take]):
                raise _APIError("GitHub returned fewer usable search results than advertised")
            observed_at = _utcnow()
            records.extend(_metadata(item, observed_at) for item in items[:take])
            if len(records) >= target:
                break
    except _APIError as error:
        detail["error"] = str(error)

    detail["returned_count"] = len(records)
    detail["sampled"] = detail.get("total_count", 0) > limit
    detail["complete"] = "error" not in detail
    return records, detail


def load_snapshot_history(output_dir: Path, *, strict_latest: bool = False) -> list[dict]:
    """Read GitHub observations, optionally rejecting a corrupt latest dated file."""
    snapshots = []
    paths = sorted(Path(output_dir).glob("????????T????????????Z.json"))
    for path in paths:
        try:
            with path.open(encoding="utf-8") as source:
                value = json.load(source)
            collected = _parse_time(value.get("collected_at")) if isinstance(value, dict) else None
            if collected is None or not isinstance(value.get("repositories"), list):
                raise ValueError("Invalid snapshot structure")
            if strict_latest and (collected.strftime(_SNAPSHOT_NAME_FORMAT) != path.name
                                  or type(value.get("complete")) is not bool):
                raise ValueError("Invalid snapshot timestamp or completeness marker")
        except (OSError, ValueError) as error:
            if strict_latest and path == paths[-1]:
                raise ValueError("Latest GitHub snapshot is invalid") from error
        else:
            snapshots.append(value)
    return sorted(snapshots, key=lambda value: _parse_time(value["collected_at"]))


def validate_publication_quality(snapshot: dict) -> None:
    """Require the current eligibility policy and its expected repository metadata."""
    provenance = snapshot.get("provenance")
    if not isinstance(provenance, dict) or provenance.get("quality_policy_version") != QUALITY_POLICY_VERSION:
        raise ValueError("AWS publication requires a fresh discovery snapshot collected under the current quality policy")
    repositories = snapshot["repositories"]
    if len(repositories) != len(_repo_map(snapshot)) or any(
        not _valid_observation(repo) or not _public_original(repo) or _quality_exclusions(repo)
        for repo in repositories
    ):
        raise ValueError("Latest GitHub snapshot contains invalid repository metadata for the current quality policy")


def _write_snapshot(output_dir: Path, snapshot: dict, collected_at: datetime) -> None:
    destination = output_dir / collected_at.strftime(_SNAPSHOT_NAME_FORMAT)
    atomic_json(destination, snapshot)


def _repo_map(snapshot: dict) -> dict[str, dict]:
    return {repo_id: repo for repo in snapshot.get("repositories", [])
            if isinstance(repo, dict) and (repo_id := _id(repo)) is not None}


def _cohort_candidates(groups: list[list[dict]]) -> dict[str, dict]:
    """Interleave results so a broad topic cannot consume the whole cohort."""
    candidates = {}
    for offset in range(max(map(len, groups), default=0)):
        for group in groups:
            if offset < len(group):
                repo = group[offset]
                candidates[_id(repo)] = repo
    return candidates


def _refresh(api: _GitHubAPI, previous: dict[str, dict], discovered: dict[str, dict]) -> tuple[dict[str, dict], dict]:
    refreshed = {}
    detail = {"tracked": len(previous), "from_search": 0, "looked_up": 0, "unavailable": 0,
              "excluded_by_quality": 0, "errors": {}}
    for repo_id, old in previous.items():
        if repo_id in discovered:
            repo = discovered[repo_id]
            detail["from_search"] += 1
        else:
            try:
                # Numeric IDs survive repository renames and link the new observation to its history.
                result = api.get(f"/repositories/{repo_id}")
                if result is not None and _id(result) != repo_id:
                    raise _APIError("GitHub returned a different repository ID")
                if result is not None and _public_original(result) and not _valid_observation(result):
                    raise _APIError("GitHub returned incomplete repository metadata")
            except _APIError as error:
                detail["errors"][repo_id] = str(error)
                continue
            detail["looked_up"] += 1
            if result is None:
                detail["unavailable"] += 1
                continue
            repo = _metadata(result, _utcnow())
        if not _public_original(repo):
            detail["unavailable"] += 1
            continue
        if _quality_exclusions(repo):
            detail["excluded_by_quality"] += 1
            continue
        refreshed[repo_id] = {**repo, "first_observed_at": old.get("first_observed_at") or old.get("observed_at") or repo["observed_at"]}
    return refreshed, detail


def _select_cohort(refreshed: dict[str, dict], discovered: dict[str, dict], cap: int, as_of: datetime) -> list[dict]:
    current = list(refreshed.values())
    additions = [dict(repo, first_observed_at=repo["observed_at"]) for repo_id, repo in discovered.items()
                 if repo_id not in refreshed]
    # Save new observations for a full scoring window before rotating a few
    # slots. Older, inactive observations yield their slots first.
    protected = []
    mature = []
    for repo in current:
        first = _parse_time(repo.get("first_observed_at")) or as_of
        (protected if as_of - first < MIN_OBSERVED_SPAN else mature).append(repo)
    mature.sort(key=lambda repo: _eligible(repo, as_of), reverse=True)
    rotation = min(max(1, cap // 8), len(additions), len(mature)) if cap > 1 else 0
    retained_count = min(len(mature), max(0, cap - len(protected) - rotation))
    return (protected + mature[:retained_count] + additions + mature[retained_count:])[:cap]


def collect_snapshot(output_dir: Path, max_repos: int = 120, token: str | None = None) -> dict:
    """Refresh the tracked cohort and persist a dated, bounded discovery snapshot."""
    if type(max_repos) is not int or max_repos <= 0:
        raise ValueError("max_repos must be a positive integer")
    output_dir = Path(output_dir)
    history = load_snapshot_history(output_dir)
    # Keep the last complete cohort as the refresh source after a partial run.
    previous = next((value for value in reversed(history) if value.get("complete") is True), history[-1] if history else {})
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "open-source-radar",
        "X-GitHub-Api-Version": API_VERSION,
    }
    token = token or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    started_at = _utcnow()
    fresh_day = (started_at - NEW_WINDOW).date().isoformat()
    push_day = (started_at - PUSH_WINDOW).date().isoformat()
    stages = (("new", f"created:>={fresh_day}"), ("emerging", f"created:<={fresh_day}"))
    limit = min(_MAX_CANDIDATES_PER_QUERY, max(2, max_repos))
    groups = []
    queries = []
    with httpx.Client(base_url="https://api.github.com", headers=headers, timeout=10.0) as client:
        api = _GitHubAPI(client)
        for stage, created in stages:
            for topic in TOPICS:
                query = f"topic:{topic} is:public fork:false archived:false pushed:>={push_day} stars:<{STAR_LIMIT} {created}"
                records, detail = _sample_query(api, query, limit)
                groups.append(records)
                queries.append({"topic": topic, "stage": stage, **detail})
        sampled = _cohort_candidates(groups)
        excluded = {repo_id: reasons for repo_id, repo in sampled.items()
                    if (reasons := _quality_exclusions(repo))}
        search_cutoff = _utcnow()
        discovered = {repo_id: repo for repo_id, repo in sampled.items()
                      if repo_id not in excluded and _eligible(repo, search_cutoff)}
        prior_cohort = _repo_map(previous)
        tracked = {repo_id: repo for repo_id, repo in prior_cohort.items()
                   if _public_original(repo) and not _quality_exclusions(repo)}
        # Existing cohort members also need observations when their push age or star
        # count takes them outside the search filters. Eligibility is checked again when ranking.
        refreshed, refresh = _refresh(api, tracked, sampled)

    collected_at = _utcnow()
    repositories = _select_cohort(refreshed, discovered, max_repos, collected_at)
    active_topics = [_corroborated_topics(repo) for repo in repositories if _eligible(repo, collected_at)]
    snapshot = {
        "collected_at": _iso(collected_at),
        "complete": all(query["complete"] for query in queries) and not refresh["errors"],
        "repositories": repositories,
        "queries": queries,
        "provenance": {
            "source": "GitHub REST API",
            "api_version": API_VERSION,
            "started_at": _iso(started_at),
            "coverage": "Bounded sample of recently updated search results by topic and repository age",
            "exhaustive": False,
            "max_repos": max_repos,
            "tracked_from": previous.get("collected_at"),
            "quality_policy_version": QUALITY_POLICY_VERSION,
            "quality_policy_note": QUALITY_POLICY_NOTE,
            "sampled_unique_repositories": len(sampled),
            "quality_excluded_sampled_repositories": len(excluded),
            "eligible_sampled_repositories": len(discovered),
            "quality_exclusion_reasons": dict(Counter(reason for reasons in excluded.values() for reason in reasons)),
            "prior_repositories_pruned": len(prior_cohort) - len(tracked),
            "quality_topic_counts": {"all": len(active_topics),
                                     **{topic: sum(topic in topics for topics in active_topics) for topic in TOPICS}},
            "refresh": refresh,
        },
    }
    _write_snapshot(output_dir, snapshot, collected_at)
    return snapshot


def _baseline_index(history: list[dict], collected: datetime) -> dict[str, list[tuple[datetime, int]]]:
    index: dict[str, list[tuple[datetime, int]]] = {}
    for snapshot in history:
        when = _parse_time(snapshot.get("collected_at"))
        if snapshot.get("complete") is not True or when is None or when >= collected:
            continue
        for repo_id, repo in _repo_map(snapshot).items():
            observed = _parse_time(repo.get("observed_at")) or when
            stars = _stars(repo)
            if stars is not None and observed <= when:
                index.setdefault(repo_id, []).append((observed, stars))
    for observations in index.values():
        # Newest first lets ranking take the closest observation at least seven days back.
        observations.sort(reverse=True)
    return index


def _scored_board(rows: list[dict]) -> list[dict]:
    positive = sorted(row["signals"]["stars_per_day"] for row in rows if (row["signals"]["stars_per_day"] or 0) > 0)
    ranked = []
    for row in rows:
        signals = dict(row["signals"])
        rate = signals["stars_per_day"]
        score = None
        label = row["score_label"]
        if rate is not None:
            # Rank against the positive rates on this board. The right insertion point
            # assigns equal growth rates the same percentile, including all ties.
            growth = bisect.bisect_right(positive, rate) / len(positive) if rate > 0 else 0.0
            signals["growth_percentile"] = growth
            score = round(100 * (0.60 * growth + 0.25 * signals["activity"] + 0.15 * signals["freshness"]), 2)
            label = "Discovery score"
        ranked.append({**row, "score": score, "score_label": label, "signals": signals})
    # Put unscored observations after measured rows and break ties deterministically.
    return sorted(ranked, key=lambda row: (
        row["score"] is None, -(row["score"] or 0), row["signals"]["days_since_push"],
        -row["stars"], row["full_name"].casefold(), row["repo_id"],
    ))


def build_discovery_boards(snapshot: dict, history: list[dict]) -> dict[str, list[dict]]:
    """Rank the observed cohort per topic, with unscored first observations."""
    boards: dict[str, list[dict]] = {topic: [] for topic in ("all", *TOPICS)}
    collected = _parse_time(snapshot.get("collected_at"))
    if collected is None:
        return {f"{topic}:discovery": [] for topic in boards}
    complete = snapshot.get("complete") is True
    index = _baseline_index(history, collected) if complete else {}
    for repo_id, repo in _repo_map(snapshot).items():
        if not _eligible(repo, collected):
            continue
        topics = _corroborated_topics(repo)
        if _quality_exclusions(repo, topics):
            continue
        observed = _parse_time(repo.get("observed_at")) or collected
        if observed > collected or not isinstance(repo.get("full_name"), str) or not isinstance(repo.get("html_url"), str):
            continue
        age_days = (collected - _parse_time(repo["created_at"])).total_seconds() / SECONDS_PER_DAY
        push_days = (collected - _parse_time(repo["pushed_at"])).total_seconds() / SECONDS_PER_DAY
        stars = _stars(repo)
        # Only observations of the total star count can provide a net-change baseline.
        # Aggregate history describes the remaining stars and cannot fill this gap.
        baseline = next((item for item in index.get(repo_id, ()) if observed - item[0] >= MIN_OBSERVED_SPAN), None)
        delta = span = rate = None
        if baseline is not None:
            delta = stars - baseline[1]
            span = (observed - baseline[0]).total_seconds() / SECONDS_PER_DAY
            rate = delta / span
        row = {
            "repo_id": repo_id,
            "full_name": repo["full_name"],
            "url": repo["html_url"],
            "description": repo.get("description"),
            "language": repo.get("language"),
            "topics": topics,
            "stars": stars,
            "score_label": "Newly discovered" if complete else "Snapshot incomplete",
            "observed_at": _iso(observed),
            "signals": {
                "growth_percentile": None,
                "activity": math.exp(-push_days / 30),
                "freshness": math.exp(-age_days / 90),
                "net_stars": delta,
                "stars_per_day": rate,
                "observed_days": span,
                "baseline_observed_at": _iso(baseline[0]) if baseline else None,
                "age_days": age_days,
                "days_since_push": push_days,
                "discovery_stage": "new" if age_days <= 90 else "emerging",
            },
        }
        boards["all"].append(row)
        for topic in topics:
            boards[topic].append(row)
    return {f"{topic}:discovery": _scored_board(rows) for topic, rows in boards.items()}
