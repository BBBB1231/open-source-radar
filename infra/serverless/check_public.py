"""Compare the public Radar demo with the verified December 14 publication."""

import argparse
import hashlib
import http.client
import json
import ssl
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode, urlsplit

PROJECT = Path(__file__).resolve().parents[2]
EVIDENCE = PROJECT / "evidence"
VERSION = "f0e1a197da14499481dc4da2f7c879f3"
REQUEST_INTERVAL = 0.6
SECURITY_HEADERS = {
    "content-security-policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load_expected():
    sys.path.insert(0, str(PROJECT))
    from radar.github_ingest import build_discovery_boards
    from radar.star_history import weekly_boards

    receipt_path = EVIDENCE / "public-weekly-acceptance.json"
    receipt = json.loads(receipt_path.read_bytes())
    require(receipt["passed"] and receipt["expected_version"] == VERSION, "Invalid prior acceptance receipt")
    for filename, expected_hash in receipt["sources_sha256"].items():
        actual_hash = hashlib.sha256((EVIDENCE / filename).read_bytes()).hexdigest()
        require(actual_hash == expected_hash, f"Baseline evidence hash mismatch in {filename}")
    snapshot_path = EVIDENCE / "discovery-cloud-quality.json"
    discovery = json.loads(snapshot_path.read_bytes())
    weekly = json.loads((EVIDENCE / "star-history-demo.json").read_bytes())
    historical = json.loads((EVIDENCE / "historical-verified.json").read_bytes())
    boards = build_discovery_boards(discovery, [])
    derived_weekly, provenance = weekly_boards(snapshot_path, weekly)
    boards.update(derived_weekly, **{"all:historical": historical["rows"]})
    counts = {key: len(rows) for key, rows in boards.items()}
    baseline_counts = {key: value["rows"] for key, value in receipt["boards"].items()}
    require(counts == baseline_counts, "Reconstructed expected counts differ from prior public acceptance")
    require(len(counts) == 11 and sum(counts.values()) == 1379, "Unexpected baseline publication size")
    return boards, provenance, receipt_path


class Client:
    def __init__(self, origin, report):
        parsed = urlsplit(origin)
        self.connection = http.client.HTTPSConnection(
            parsed.hostname, parsed.port or 443, timeout=15, context=ssl.create_default_context(),
        )
        self.report = report
        self.last_start = None

    def connect(self):
        self.connection.connect()
        peer = self.connection.sock
        certificate = peer.getpeercert()
        self.report["tls"] = {
            "verified": True,
            "protocol": peer.version(),
            "subject_alt_name": certificate["subjectAltName"],
            "expires": certificate["notAfter"],
            "certificate_sha256": hashlib.sha256(peer.getpeercert(binary_form=True)).hexdigest(),
        }

    def request(self, method, path, expected_status=200, query=None):
        if self.last_start is not None:
            time.sleep(max(0, REQUEST_INTERVAL - (time.monotonic() - self.last_start)))
        target = path + ("?" + urlencode(query) if query else "")
        self.last_start = time.monotonic()
        self.connection.request(method, target, headers={"Origin": "https://acceptance.invalid"})
        response = self.connection.getresponse()
        self.report["http_requests"] += 1
        body = response.read()
        headers = dict((key.lower(), value) for key, value in response.getheaders())
        label = f"{method} {path}"
        require(response.status == expected_status, f"{label} returned HTTP {response.status}, expected {expected_status}")
        for key, value in SECURITY_HEADERS.items():
            require(headers.get(key) == value, f"{label} missing expected {key}")
        require(not any(key.startswith("access-control-") for key in headers), f"{label} includes CORS headers")
        if method == "HEAD":
            require(body == b"", f"{label} unexpectedly returned a body")
        return headers, body


def check_transport(client, report):
    for path, mime, expected in (
        ("/", "text/html", b"Open-Source Radar"),
        ("/static/radar.js", "javascript", b"/api/boards?"),
        ("/static/radar.css", "text/css", b".repo-description"),
    ):
        headers, body = client.request("GET", path)
        require(mime in headers.get("content-type", "") and expected in body, f"Unexpected content at {path}")
        head_headers, _ = client.request("HEAD", path)
        require(head_headers.get("content-type") == headers.get("content-type"), f"HEAD media type differs at {path}")
        require(head_headers.get("etag") == headers.get("etag"), f"HEAD ETag differs at {path}")
        report["checks"][path] = {
            "GET": 200, "HEAD": 200, "media_type": headers["content-type"],
            "get_content_length": headers.get("content-length"),
            "head_content_length": head_headers.get("content-length"),
        }
    _, health = client.request("GET", "/health")
    require(json.loads(health) == {"status": "ok"}, "Health response is not OK")
    report["checks"]["/health"] = {"GET": 200}
    headers, _ = client.request("POST", "/api/boards", expected_status=405)
    require(set(headers.get("allow", "").replace(" ", "").split(",")) == {"GET", "HEAD"}, "Unexpected Allow header")
    report["checks"]["POST /api/boards"] = 405
    client.request("GET", "/docs", expected_status=404)
    report["checks"]["/docs"] = {"GET": 404}
    for query, code in (({"mode": "invalid"}, 422), ({"limit": 101}, 422), ({"cursor": "!"}, 400)):
        client.request("GET", "/api/boards", expected_status=code, query=query)
    report["checks"]["invalid_inputs_rejected"] = True


def check_board(client, key, expected, provenance):
    topic, mode = key.split(":")
    size = 20 if mode == "weekly" else 100
    rows, cursors = [], set()
    pages = 0
    query = {"topic": topic, "mode": mode, "limit": size}
    while True:
        headers, body = client.request("GET", "/api/boards", query=query)
        require(headers.get("cache-control") == "no-store", f"Board {key} failed cache policy")
        page = json.loads(body)
        require(
            page["version"] == VERSION and page["topic"] == topic and page["mode"] == mode,
            f"Board {key} returned an unexpected version/topic/mode",
        )
        require(page["provenance"] == provenance, f"Board {key} differs from published status provenance")
        items = page["items"]
        require(isinstance(items, list) and 0 < len(items) <= size, f"Board {key} returned an invalid page size")
        for offset, item in enumerate(items, len(rows)):
            require(
                offset < len(expected) and expected[offset] == item,
                f"Board {key} differs from the saved publication at rank {offset + 1}",
            )
        rows.extend(items)
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break
        require(isinstance(cursor, str) and cursor not in cursors and len(rows) < len(expected), f"Invalid cursor on {key}")
        cursors.add(cursor)
        query["cursor"] = cursor
    require(len(rows) == len(expected), f"Incomplete {key}: got {len(rows)} rows, expected {len(expected)}")
    unique = len({row["repo_id"] for row in rows})
    require(unique == len(rows), f"Duplicate repository on {key}")
    return {"rows": len(rows), "unique_repository_ids": unique, "pages": pages, "same_order_and_public_fields_as_source": True}


def verify(origin, report):
    boards, weekly_provenance, receipt_path = load_expected()
    report["baseline_evidence"] = str(receipt_path.relative_to(PROJECT))
    client = Client(origin, report)
    try:
        client.connect()
        check_transport(client, report)
        headers, body = client.request("GET", "/api/status")
        require(headers.get("cache-control") == "no-store", "Status failed cache policy")
        status = json.loads(body)
        report["status"] = {key: status[key] for key in ("source", "ready", "status", "version", "generated_at")}
        require(
            status["source"] == "dynamodb" and status["ready"] is True and status["status"] == "ready"
            and status["version"] == VERSION,
            "The expected DynamoDB publication is not ready",
        )
        require(status["provenance"]["weekly"] == weekly_provenance, "Weekly provenance differs from baseline")
        for key, expected in boards.items():
            report["boards"][key] = check_board(client, key, expected, status["provenance"])
        report["totals"] = {"boards": len(report["boards"]), "rows": sum(item["rows"] for item in report["boards"].values())}
        report["passed"] = True
    finally:
        client.connection.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    origin = args.url.rstrip("/")
    parsed = urlsplit(origin)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or parsed.path or parsed.query or parsed.fragment:
        parser.error("Provide a plain HTTPS origin")
    report = {
        "started_at": datetime.now(UTC).isoformat(),
        "url": origin,
        "expected_version": VERSION,
        "request_interval_seconds": REQUEST_INTERVAL,
        "http_requests": 0,
        "checks": {},
        "boards": {},
        "passed": False,
    }
    try:
        verify(origin, report)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
        report["error"] = str(error)
    report["finished_at"] = datetime.now(UTC).isoformat()
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
