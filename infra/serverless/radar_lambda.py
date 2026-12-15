"""Serve the existing Radar website through an API Gateway HTTP API."""

import json
import os
from datetime import UTC, datetime

from mangum import Mangum

from radar.web import app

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
DEADLINE = os.getenv("RADAR_DEMO_EXPIRES_AT")
EXPIRES_AT = datetime.strptime(DEADLINE, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) if DEADLINE else None

serve = Mangum(app, lifespan="off")


def reply(status, detail, **headers):
    return {
        "statusCode": status,
        "body": json.dumps({"detail": detail}),
        "isBase64Encoded": False,
        "headers": {"content-type": "application/json", "cache-control": "no-store", **headers},
    }


def handler(event, context):
    request_context = event.get("requestContext", {})
    http = request_context.get("http", {})
    method = http.get("method")
    if event.get("version") != "2.0" or not method:
        response = reply(400, "Unsupported request format.")
    elif method not in {"GET", "HEAD"}:
        response = reply(405, "Method not allowed.", allow="GET, HEAD")
    elif EXPIRES_AT and datetime.now(UTC) >= EXPIRES_AT:
        response = reply(410, "The public Radar demo has ended.")
    else:
        # FastAPI's GET decorators do not automatically register HEAD routes.
        if method == "HEAD":
            event = {**event, "requestContext": {**request_context, "http": {**http, "method": "GET"}}}
        response = serve(event, context)
        if response["statusCode"] >= 400:
            response["headers"]["cache-control"] = "no-store"
    response["headers"].update(SECURITY_HEADERS)
    if method == "HEAD":
        response.update(body="", isBase64Encoded=False)
    return response
