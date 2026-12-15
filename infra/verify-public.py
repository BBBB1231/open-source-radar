"""Check the public Radar endpoint with normal TLS validation.

--allow-empty permits a transport-only result before the first publication.
--load-users 10 checks 60 working-data requests for zero errors and p95 < 1 s.
"""
import argparse
import asyncio
import json
import math
import socket
import ssl
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_certificate(origin, report):
    host = urlsplit(origin)
    # Use system trust roots and pass the origin hostname for verification and SNI.
    context = ssl.create_default_context()
    with socket.create_connection((host.hostname, host.port or 443), timeout=15) as sock:
        with context.wrap_socket(sock, server_hostname=host.hostname) as tls:
            cert = tls.getpeercert()
            report["certificate"] = {k: cert.get(k) for k in ("issuer", "subjectAltName", "notBefore", "notAfter")}
            report["tls_protocol"] = tls.version()


async def check_transport(client, origin, report):
    check_certificate(origin, report)
    checks = report["checks"]
    # The last response is the status document used to start the data checks.
    for path in ("/", "/health", "/static/radar.js", "/static/radar.css", "/api/status"):
        response = await client.get(path)
        checks[path] = response.status_code
        require(response.status_code == 200, f"{path} returned HTTP {response.status_code}")
        require(response.headers.get("x-content-type-options") == "nosniff", f"{path} missing nosniff")
        require(response.headers.get("x-frame-options") == "DENY", f"{path} missing frame protection")
    status = response.json()
    require(isinstance(status, dict) and status.get("source") == "dynamodb", "Cloud index unavailable")
    report["status"] = status
    # Inspect the redirect itself so an eventual HTTPS 200 cannot mask a wrong status or target.
    redirect = await client.get("http://" + urlsplit(origin).netloc + "/health")
    checks["http_redirect"] = redirect.status_code
    require(redirect.status_code == 308 and redirect.headers.get("location") == origin + "/health",
            "HTTP did not redirect to the HTTPS origin")
    checks["post_rejected"] = (await client.post("/api/boards")).status_code
    require(checks["post_rejected"] == 403, "Public POST was not rejected")
    for query in ("topic=invalid", "mode=invalid", "limit=101"):
        require((await client.get("/api/boards?" + query)).status_code == 422, f"Accepted invalid {query}")
    checks["invalid_inputs_rejected"] = True
    return status


def check_provenance(status):
    historical = status["provenance"]["historical"]
    discovery = status["provenance"]["discovery"]
    # The eight-day replay needs all 192 hourly files, even if a partial replay serves rows.
    require(historical.get("source") == "GH Archive"
            and historical.get("start_date") == "2023-02-01"
            and historical.get("target_date") == historical.get("end_date") == "2023-02-08"
            and historical.get("coverage_complete") is True
            and historical.get("raw_files") == 192 and historical.get("raw_bytes", 0) > 1_000_000_000
            and historical.get("event_rows", 0) > 0, "Historical evidence lacks the complete eight-day replay")
    require(discovery.get("source") == "GitHub REST API" and discovery.get("complete") is True
            and discovery.get("tracked_repositories", 0) > 0 and discovery.get("collected_at"),
            "Discovery evidence lacks a complete dated collection")


async def check_boards(client, status, allow_empty, report):
    ready = status.get("ready") is True
    # A transport-only verdict requires an explicitly empty index with no active version.
    if ready:
        require(status.get("version") and status.get("status") == "ready", "Missing active version")
        check_provenance(status)
    else:
        require(allow_empty and status.get("ready") is False and status.get("status") == "empty"
                and status.get("version") is None, "First complete index unavailable")
    summaries = report["boards"] = {}
    # This initial release check covers the unfiltered Discovery and Historical boards.
    # For each board it checks the first page and at most one continuation.
    for mode in ("discovery", "historical"):
        params = {"mode": mode, "limit": 20}
        response = await client.get("/api/boards", params=params)
        response.raise_for_status()
        page = response.json()
        items = page["items"]
        require(page["version"] == status["version"] and isinstance(items, list), f"Invalid {mode} page")
        require(bool(items) == ready, f"Unexpected {mode} row count for index state")
        summaries[mode] = {"first_page_rows": len(items), "version": page["version"]}
        if page["next_cursor"]:
            require(ready, f"Unexpected {mode} cursor on an empty index")
            params["cursor"] = page["next_cursor"]
            response = await client.get("/api/boards", params=params)
            response.raise_for_status()
            following = response.json()
            require(following["version"] == page["version"] and following["items"], f"Invalid next {mode} page")
            # Compare IDs across both pages to catch repeated ranks at the cursor boundary.
            ids = [r["repo_id"] for r in items + following["items"]]
            require(len(ids) == len(set(ids)), f"Duplicate repository in {mode} pages")
            summaries[mode]["pagination_without_duplicates"] = True
    return "passed" if ready else "pending"


async def measure_request(client):
    started = time.perf_counter()
    sample = {"status": None, "rows": 0}
    try:
        response = await client.get("/api/boards", params={"limit": 20})
        sample["status"] = response.status_code
        # A 200 response still needs a nonempty board to count as a successful sample.
        if response.status_code == 200:
            body = response.json()
            items = body.get("items") if isinstance(body, dict) else None
            if isinstance(items, list):
                sample["rows"] = len(items)
    except (httpx.HTTPError, ValueError) as exc:
        sample["error"] = type(exc).__name__
    sample["seconds"] = time.perf_counter() - started
    return sample


async def measure_user(origin):
    samples = []
    async with httpx.AsyncClient(base_url=origin, timeout=15) as client:
        for attempt in range(6):
            sample = await measure_request(client)
            samples.append(sample)
            if attempt < 5:
                # Space request starts by at least one second without adding to measured latency.
                await asyncio.sleep(max(0, 1 - sample["seconds"]))
    return samples


def summarize_load(groups):
    samples = [sample for group in groups for sample in group]
    seconds = sorted(sample["seconds"] for sample in samples)
    # Use nearest rank on the observed samples, including failed requests.
    p95 = seconds[math.ceil(len(seconds) * .95) - 1]
    errors = sum(s["status"] != 200 or s["rows"] == 0 for s in samples)
    return {"users": len(groups), "requests": len(samples), "errors": errors,
            "schedule": "Six sequential requests per client, at most one per second. Includes TLS startup.",
            "scope": "One client location, ten concurrent demonstration clients.",
            "p50_ms": round(seconds[math.ceil(len(seconds) * .50) - 1] * 1000, 2),
            "p95_ms": round(p95 * 1000, 2), "criterion": "60 nonempty HTTP 200 responses and p95 below 1000 ms",
            "passed": len(groups) == 10 and len(samples) == 60 and errors == 0 and p95 < 1,
            "samples": samples}


async def verify(origin, allow_empty, users):
    verdicts = {"transport": "not_run", "data": "not_run", "load": "not_run" if users else "not_requested"}
    report = {"checked_at": datetime.now(timezone.utc).isoformat(), "url": origin,
              "tls_verification": "required", "checks": {}, "verdicts": verdicts}
    stage = "transport"
    try:
        async with httpx.AsyncClient(base_url=origin, timeout=15) as client:
            status = await check_transport(client, origin, report)
            verdicts[stage] = "passed"
            stage = "data"
            verdicts[stage] = await check_boards(client, status, allow_empty, report)
        if users:
            stage = "load"
            require(verdicts["data"] == "passed", "Load test requires a complete published index")
            groups = await asyncio.gather(*(measure_user(origin) for _ in range(users)))
            report["latency"] = summarize_load(groups)
            require(report["latency"]["passed"], "Latency or successful-response criterion failed")
            verdicts[stage] = "passed"
    except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError) as exc:
        # Preserve completed verdicts and any collected evidence when a later stage fails.
        verdicts[stage] = "failed"
        report["error"] = str(exc)
        report["acceptance"] = f"{stage} checks failed"
        return report
    report["acceptance"] = "public data checks passed" if verdicts["data"] == "passed" else "transport only; dataset pending"
    return report


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-empty", action="store_true")
    parser.add_argument("--load-users", type=int, choices=(0, 10), default=0)
    args = parser.parse_args()
    origin = args.url.rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username is not None:
        parser.error("Use a plain HTTPS project origin")
    report = await verify(origin, args.allow_empty, args.load_users)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(report, indent=2)
    args.output.write_text(rendered + "\n")
    print(rendered)
    return int("failed" in report["verdicts"].values())


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
