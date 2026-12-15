"""Collect public weekly counts for stars still active when GitHub answered."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import deque
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx

from .common import atomic_json
from .github_ingest import TOPICS, _corroborated_topics, _parse_time

API_VERSION = "2026-03-10"
API_ROOT = "https://api.github.com"
RESERVE = 5
MAX_SAMPLE = 40
WEEK_SECONDS = 7 * 86400
RATE_HEADERS = ("x-ratelimit-remaining", "x-ratelimit-limit", "x-ratelimit-reset",
                "x-ratelimit-resource", "retry-after", "x-github-api-version-selected")


def _now():
    return datetime.now(UTC)


def _iso(at):
    return at.isoformat().replace("+00:00", "Z")


def _sample(repos, limit, at):
    # Prefer established repositories so the selected week predates fewer projects.
    # Hashing IDs within each age group makes selection independent of star counts.
    def key(repo):
        created = _parse_time(repo.get("created_at"))
        older = created is not None and created <= at - timedelta(days=15)
        return (not older, hashlib.sha256(str(repo["id"]).encode()).digest())

    groups = {topic: deque() for topic in TOPICS}
    for repo in sorted(repos, key=key):
        for topic in _corroborated_topics(repo):
            groups[topic].append(repo)
    selected = {}
    while len(selected) < limit and any(groups.values()):
        for group in groups.values():
            while group and group[0]["id"] in selected:
                group.popleft()
            if group and len(selected) < limit:
                repo = group.popleft()
                selected[repo["id"]] = repo
    return list(selected.values())


def _weeks(body):
    if not isinstance(body, list) or len(body) > 3:
        raise ValueError("invalid page")
    weeks = []
    for item in body:
        if not isinstance(item, dict):
            raise ValueError("invalid week")
        week, days, total = item.get("week"), item.get("days"), item.get("total")
        if (type(week) is not int or week <= 0 or not isinstance(days, list)
                or len(days) != 7 or any(type(v) is not int or v < 0 for v in days)
                or type(total) is not int or total != sum(days)):
            raise ValueError("invalid weekly aggregate")
        if weeks and weeks[-1]["week"] - week != WEEK_SECONDS:
            # GitHub does not guarantee UTC boundaries, including across clock changes.
            if not (WEEK_SECONDS - 7200 <= weeks[-1]["week"] - week <= WEEK_SECONDS + 7200):
                raise ValueError("overlapping or discontinuous weeks")
        weeks.append({"week": week, "total": total, "days": days})
    return weeks


def _record_response(row, response, at):
    row["http_status"] = response.status_code
    row["observed_at"] = _iso(at)
    row["headers"] = {key: response.headers[key] for key in RATE_HEADERS if key in response.headers}


def _remaining(headers):
    value = headers.get("x-ratelimit-remaining", "")
    return int(value) if value.isascii() and value.isdecimal() else 0


def collect(snapshot_path, client, limit=MAX_SAMPLE, clock=_now):
    """Select once, preflight quota, then read at most one page per unique repo."""
    if not 1 <= limit <= MAX_SAMPLE:
        raise ValueError("limit must be between 1 and 40")
    raw = Path(snapshot_path).read_bytes()
    snapshot = json.loads(raw)
    if snapshot.get("complete") is not True or not snapshot.get("repositories"):
        raise ValueError("a complete, nonempty discovery snapshot is required")
    at = clock()
    repos = snapshot["repositories"]
    selected = _sample(repos, limit, at)
    records = [{"id": r["id"], "full_name": r["full_name"], "topics": _corroborated_topics(r),
                "status": "not_requested", "observed_at": None, "http_status": None, "headers": {},
                "provider_weeks": [], "provider_week": None, "retained_stars": None, "days": None}
               for r in selected]
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION,
               "User-Agent": "Open-Source-Radar-star-history"}
    preflight = {"http_status": None, "observed_at": None, "headers": {}, "remaining_core": None}
    remaining = 0
    stop = None
    try:
        response = client.get(f"{API_ROOT}/rate_limit", headers=headers)
        _record_response(preflight, response, clock())
        if response.status_code == 200:
            value = response.json()["resources"]["core"]["remaining"]
            if type(value) is int and value >= 0:
                remaining = value
                preflight["remaining_core"] = value
        if preflight["remaining_core"] is None:
            stop = "quota_unavailable"
    except (httpx.RequestError, ValueError, KeyError, TypeError):
        stop = "quota_unavailable"

    for repo, row in zip(selected, records):
        if stop:
            break
        if remaining <= RESERVE:
            stop = "quota_reserve"
            break
        name = repo["full_name"].split("/")
        if len(name) != 2 or any(not s or s in {".", ".."} for s in name):
            row["status"] = "invalid_repository_name"
            continue
        path = "/".join(quote(s, safe="") for s in name)
        row["endpoint"] = f"{API_ROOT}/repos/{path}/stargazers/history"
        try:
            response = client.get(row["endpoint"], params={"page": 1, "per_page": 3}, headers=headers)
        except httpx.RequestError:
            row.update(status="transport_error", observed_at=_iso(clock()))
            stop = "transport_error"
            break
        _record_response(row, response, clock())
        remaining = min(remaining - 1, _remaining(response.headers))
        if response.status_code != 200:
            row["status"] = "http_error"
            if response.status_code in {403, 429} or "retry-after" in response.headers:
                stop = "provider_limit_or_denial"
            continue
        try:
            row["provider_weeks"] = _weeks(response.json())
            row["status"] = "awaiting_week_selection"
        except ValueError:
            row["status"] = "invalid_response"

    # One common week across every scored row. Keep 24 hours of boundary margin.
    cutoff = at.timestamp() - WEEK_SECONDS - 86400
    week = max((w["week"] for row in records for w in row["provider_weeks"] if w["week"] <= cutoff),
               default=None)
    for repo, row in zip(selected, records):
        if row["status"] != "awaiting_week_selection":
            continue
        match = next((w for w in row["provider_weeks"] if w["week"] == week), None)
        created = _parse_time(repo.get("created_at"))
        if match is None:
            row["status"] = "week_unavailable"
        elif created is None or created.timestamp() > week:
            row["status"] = "insufficient_repository_age"
        else:
            row.update(status="scored", provider_week=week, retained_stars=match["total"], days=match["days"])

    attempted = sum(bool(r["observed_at"]) for r in records)
    scored = sum(r["status"] == "scored" for r in records)
    return {"schema_version": 1, "api_version": API_VERSION, "source": "GitHub REST stargazers/history",
            "source_snapshot_collected_at": snapshot["collected_at"],
            "source_snapshot_sha256": hashlib.sha256(raw).hexdigest(),
            "started_at": _iso(at), "observed_at": _iso(clock()), "provider_week": week,
            "metric": "Stars created in the selected GitHub calendar week that remain active at retrieval.",
            "limitations": "Unstars are unavailable. Provider day boundaries can differ from UTC. "
                           "This exploratory sample has no population-wide or net-growth interpretation.",
            "selection": "Round robin across corroborated topics; within topic prefer repositories at least "
                         "15 days old, then SHA-256 of the numeric repository ID. One page per unique repository.",
            "quota_reserve": RESERVE, "quota_preflight": preflight, "stop_reason": stop,
            "coverage": {"cohort": len(repos), "selected": len(records), "attempted": attempted, "scored": scored},
            "complete_for_sample": bool(records) and scored == len(records), "records": records}


def weekly_boards(snapshot_path, evidence):
    """Reconcile the exact snapshot, sampling policy, observations, and each ranked value."""
    raw = Path(snapshot_path).read_bytes()
    snapshot = json.loads(raw)
    records = evidence["records"]
    started = _parse_time(evidence["started_at"])
    finished = _parse_time(evidence["observed_at"])
    collected = _parse_time(snapshot["collected_at"])
    if (evidence["schema_version"] != 1 or evidence["api_version"] != API_VERSION
            or evidence["source"] != "GitHub REST stargazers/history" or snapshot.get("complete") is not True
            or evidence["source_snapshot_sha256"] != hashlib.sha256(raw).hexdigest()
            or evidence["source_snapshot_collected_at"] != snapshot["collected_at"]
            or not started or not finished or not collected or not collected <= started <= finished
            or not isinstance(records, list) or not 1 <= len(records) <= MAX_SAMPLE):
        raise ValueError("Weekly history does not match the selected snapshot or collection window")
    repos = snapshot["repositories"]
    sample = _sample(repos, len(records), started)
    if [r["id"] for r in sample] != [r["id"] for r in records]:
        raise ValueError("Weekly history IDs do not match deterministic sample")
    weekly = [_weeks(r["provider_weeks"]) for r in records]
    cutoff = started.timestamp() - WEEK_SECONDS - 86400
    expected_week = max((w["week"] for page in weekly for w in page if w["week"] <= cutoff), default=None)
    if expected_week is None or evidence["provider_week"] != expected_week:
        raise ValueError("Weekly history missed the common completed provider week")
    rows = []
    attempted = 0
    for repo, record, weeks in zip(sample, records, weekly):
        topics = _corroborated_topics(repo)
        if repo["full_name"] != record["full_name"] or record["topics"] != topics:
            raise ValueError("Weekly history repository metadata mismatch")
        status = record["status"]
        observed = _parse_time(record["observed_at"])
        if status != "not_requested":
            attempted += 1
            if not observed or not started <= observed <= finished:
                raise ValueError("Weekly history response time outside collection")
        if record["http_status"] != 200:
            if (weeks or status not in {"not_requested", "transport_error", "http_error"}
                    or record["retained_stars"] is not None or record["days"] is not None):
                raise ValueError("Weekly history requires successful HTTP evidence for scored rows")
            continue
        source = f"{API_ROOT}/repos/{repo['full_name']}/stargazers/history"
        if record.get("endpoint") != source:
            raise ValueError("Weekly history response endpoint mismatch")
        match = next((w for w in weeks if w["week"] == expected_week), None)
        created = _parse_time(repo.get("created_at"))
        if status == "invalid_response" and not weeks:
            continue
        if match is None or not created or created.timestamp() > expected_week:
            expected = "week_unavailable" if match is None else "insufficient_repository_age"
            if status != expected or record["retained_stars"] is not None or record["days"] is not None:
                raise ValueError("Weekly history missing week or incomplete repository age")
            continue
        if (status != "scored" or record["provider_week"] != expected_week
                or type(record["retained_stars"]) is not int or record["retained_stars"] != match["total"]
                or record["days"] != match["days"]):
            raise ValueError("Weekly score disagrees with observed provider values")
        rows.append({"repo_id": str(repo["id"]), "full_name": repo["full_name"], "url": repo["html_url"],
                     "description": repo.get("description"), "language": repo.get("language"), "topics": topics,
                     "score": match["total"], "observed_at": record["observed_at"],
                     "signals": {"retained_stars": match["total"], "provider_week": expected_week,
                                 "days": match["days"]}})
    coverage = dict(cohort=len(repos), selected=len(records), attempted=attempted, scored=len(rows))
    if (not rows or coverage != evidence["coverage"]
            or evidence["complete_for_sample"] is not (len(rows) == len(records))):
        raise ValueError("Weekly history coverage disagrees with validated records")
    rows.sort(key=lambda r: (-r["score"], r["full_name"].casefold(), r["repo_id"]))
    boards = {"all:weekly": rows}
    boards.update({f"{topic}:weekly": [r for r in rows if topic in r["topics"]] for topic in TOPICS})
    provenance = {"source": "GitHub REST stargazers/history", "api_version": API_VERSION,
                  "provider_week": expected_week, "observed_at": evidence["observed_at"],
                  "source_snapshot_collected_at": snapshot["collected_at"], **coverage,
                  "complete_for_sample": evidence["complete_for_sample"]}
    return boards, provenance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--limit", type=int, default=MAX_SAMPLE)
    args = parser.parse_args()
    if args.snapshot.resolve() == args.output.resolve():
        parser.error("input and output must have distinct paths")
    with httpx.Client(timeout=15) as client:
        evidence = collect(args.snapshot, client, args.limit)
    atomic_json(args.output, evidence)
    print(json.dumps({"coverage": evidence["coverage"], "stop_reason": evidence["stop_reason"],
                      "provider_week": evidence["provider_week"]}))


if __name__ == "__main__":
    main()
