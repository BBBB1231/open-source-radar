"""The Open-Source Radar website and its read-only API."""

import base64
import binascii
import json
import logging
import os
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

LOGGER = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).with_name("static")
TOPICS = (
    {"id": "all", "label": "All repositories"},
    {"id": "ai-agents", "label": "AI agents"},
    {"id": "rag", "label": "RAG"},
    {"id": "mcp", "label": "MCP"},
    {"id": "developer-tools", "label": "Developer tools"},
)
TOPIC_IDS = {topic["id"] for topic in TOPICS}
MODES = {"discovery", "historical", "weekly"}
VERSION_PATTERN = re.compile(r"[A-Za-z0-9_.:+-]{1,128}")
SORT_KEY_PATTERN = re.compile(r"[0-9]{8,16}#[0-9]{1,32}")
NUMBER_TYPES = (int, float, Decimal)
# Only these fields may leave the service. Internal SQL and collection errors stay private.
PUBLIC_PROVENANCE_FIELDS = {
    "weekly": {
        "source": str, "api_version": str, "provider_week": NUMBER_TYPES, "observed_at": str,
        "source_snapshot_collected_at": str, "cohort": NUMBER_TYPES, "selected": NUMBER_TYPES,
        "attempted": NUMBER_TYPES, "scored": NUMBER_TYPES, "complete_for_sample": bool,
    },
    "discovery": {
        "source": str,
        "collected_at": str,
        "complete": bool,
        "tracked_repositories": NUMBER_TYPES,
        "coverage": str,
        "exhaustive": bool,
        "max_repos": NUMBER_TYPES,
        "baseline_days": NUMBER_TYPES,
        "quality_policy_version": str,
        "quality_policy_note": str,
        "sampled_unique_repositories": NUMBER_TYPES,
        "quality_excluded_sampled_repositories": NUMBER_TYPES,
        "eligible_sampled_repositories": NUMBER_TYPES,
        "prior_repositories_pruned": NUMBER_TYPES,
    },
    "historical": {
        "source": str,
        "start_date": str,
        "end_date": str,
        "target_date": str,
        "raw_bytes": NUMBER_TYPES,
        "raw_files": NUMBER_TYPES,
        "event_rows": NUMBER_TYPES,
        "coverage_complete": bool,
    },
}
LOCAL_QUERY_ENGINE = "DuckDB local validation; not an AWS query"


class InvalidIndex(Exception):
    """A configured index could not be read."""


class ExpiredCursor(Exception):
    """The index version referenced by a page no longer exists."""


def _encode_cursor(topic, mode, version, sort_key):
    payload = json.dumps([topic, mode, version, sort_key], separators=(",", ":"))
    return base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")


def _decode_cursor(cursor, topic, mode):
    # Cursors arrive from clients. Bind all four fields to the request and validate their syntax
    # before a version can enter a local file path or a rank can enter a DynamoDB key.
    try:
        payload = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        )
        values = json.loads(payload)
        if not isinstance(values, list) or len(values) != 4:
            raise ValueError
        cursor_topic, cursor_mode, version, sort_key = values
        if (
            (cursor_topic, cursor_mode) != (topic, mode)
            or not isinstance(version, str)
            or not VERSION_PATTERN.fullmatch(version)
            or not isinstance(sort_key, str)
            or not SORT_KEY_PATTERN.fullmatch(sort_key)
            or _encode_cursor(topic, mode, version, sort_key) != cursor
        ):
            raise ValueError
        return version, sort_key
    except (ValueError, UnicodeError, binascii.Error) as exc:
        raise HTTPException(400, "The cursor is invalid for this board.") from exc


def _version(metadata):
    version = metadata.get("version")
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise InvalidIndex("The index has an invalid version.")
    return version


def _public_provenance(metadata):
    provenance = (metadata or {}).get("provenance")
    if not isinstance(provenance, dict):
        return {}

    result = {}
    for mode, fields in PUBLIC_PROVENANCE_FIELDS.items():
        record = provenance.get(mode)
        if not isinstance(record, dict):
            continue
        result[mode] = {name: record[name] for name, kind in fields.items() if isinstance(record.get(name), kind)}
        counts = record.get("quality_topic_counts")
        if mode == "discovery" and isinstance(counts, dict):
            result[mode]["quality_topic_counts"] = {
                topic["id"]: counts[topic["id"]] for topic in TOPICS
                if isinstance(counts.get(topic["id"]), NUMBER_TYPES)
            }
        if mode == "historical" and record.get("query_engine") == LOCAL_QUERY_ENGINE:
            result[mode]["query_engine"] = LOCAL_QUERY_ENGINE
    return result


class LocalIndex:
    source = "local"

    def __init__(self, path):
        self.path = path

    @staticmethod
    def _read(path):
        try:
            with path.open(encoding="utf-8") as file:
                index = json.load(file)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            raise InvalidIndex("Could not read the local index.") from exc
        if not isinstance(index, dict) or not isinstance(index.get("boards"), dict):
            raise InvalidIndex("The local index has an invalid structure.")
        _version(index)
        return index

    def active(self):
        return self._read(self.path)

    def metadata(self, version):
        index = self._read(self.path.parent / "versions" / f"{version}.json")
        if index and _version(index) != version:
            raise InvalidIndex("The local index has an unexpected version.")
        return index

    def page(self, metadata, topic, mode, limit, after=None):
        rank, _, repo_id = (after or "0").partition("#")
        count = int(rank)
        rows = metadata["boards"].get(f"{topic}:{mode}", [])
        if not isinstance(rows, list):
            raise InvalidIndex("The local board is invalid.")
        # Confirm the cursor still identifies the same ranked item before taking the next slice.
        if after and (
            count < 1 or count > len(rows) or str(rows[count - 1]["repo_id"]) != repo_id
        ):
            raise ExpiredCursor
        items = rows[count : count + limit]
        next_key = None
        if count + len(items) < len(rows):
            next_key = f'{count + len(items):08d}#{items[-1]["repo_id"]}'
        return items, next_key

    def has_data(self, metadata):
        return any(metadata["boards"].values())


@lru_cache(maxsize=4)
def _dynamo_client(region):
    import boto3

    return boto3.client("dynamodb", region_name=region)


class DynamoIndex:
    source = "dynamodb"

    def __init__(self, table, region):
        self.table = table
        self.region = region

    @staticmethod
    def _decode_item(item):
        from boto3.dynamodb.types import TypeDeserializer

        decoder = TypeDeserializer()
        return {key: decoder.deserialize(value) for key, value in item.items()}

    def _metadata_item(self, partition, sort_key):
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            result = _dynamo_client(self.region).get_item(
                TableName=self.table,
                Key={"pk": {"S": partition}, "sk": {"S": sort_key}},
                ConsistentRead=True,
            )
        except (BotoCoreError, ClientError) as exc:
            raise InvalidIndex("Could not read DynamoDB index metadata.") from exc
        if "Item" not in result:
            return None
        item = self._decode_item(result["Item"])
        _version(item)
        return item

    def active(self):
        return self._metadata_item("control", "active")

    def metadata(self, version):
        item = self._metadata_item("version", version)
        if item and _version(item) != version:
            raise InvalidIndex("DynamoDB metadata has an unexpected version.")
        return item

    def page(self, metadata, topic, mode, limit, after=None):
        from botocore.exceptions import BotoCoreError, ClientError

        version = _version(metadata)
        # The partition pins version, topic and mode. Zero-padded rank sorts rows within it.
        pk = f"v#{version}#t#{topic}#m#{mode}"
        query = {
            "TableName": self.table,
            "KeyConditionExpression": "pk = :pk",
            "ExpressionAttributeValues": {":pk": {"S": pk}},
            "ConsistentRead": True,
            "Limit": limit + 1,
        }
        if after:
            query["ExclusiveStartKey"] = {"pk": {"S": pk}, "sk": {"S": after}}
        try:
            result = _dynamo_client(self.region).query(**query)
        except (BotoCoreError, ClientError) as exc:
            raise InvalidIndex("Could not query the DynamoDB board.") from exc
        rows = result.get("Items", [])
        # Return at most the public limit. Resume after the last row actually sent so the
        # one-row lookahead becomes the first row on the next page.
        has_more = len(rows) > limit or bool(result.get("LastEvaluatedKey"))
        items = [self._decode_item(row) for row in rows[:limit]]
        next_key = items[-1]["sk"] if has_more and items else None
        for item in items:
            item.pop("pk", None)
            item.pop("sk", None)
        return items, next_key

    def has_data(self, metadata):
        # The original two boards are required. A release advertising weekly history must
        # also serve rows for that mode under the same immutable version.
        modes = ["discovery", "historical"]
        if metadata.get("provenance", {}).get("weekly"):
            modes.append("weekly")
        return all(self.page(metadata, "all", mode, 1)[0] for mode in modes)


def _index():
    table = os.getenv("RADAR_TABLE")
    if table:
        return DynamoIndex(table, os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION"))
    return LocalIndex(Path(os.getenv("RADAR_INDEX_PATH", "data/index.json")))


app = FastAPI(title="Open-Source Radar", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(InvalidIndex)
def unavailable_index(_request: Request, error: InvalidIndex):
    LOGGER.error("Radar index unavailable: %s", error, exc_info=error)
    return JSONResponse(
        {"detail": "The radar index is temporarily unavailable."},
        status_code=503,
        headers={"Cache-Control": "no-store"},
    )


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/status")
def status(response: Response):
    response.headers["Cache-Control"] = "no-store"
    index = _index()
    metadata = index.active()
    # A published pointer alone is insufficient to report that boards are ready.
    ready = bool(metadata and index.has_data(metadata))
    return {
        "ready": ready,
        "status": "ready" if ready else "empty",
        "source": index.source,
        "version": metadata.get("version") if metadata else None,
        "generated_at": metadata.get("generated_at") if metadata else None,
        "topics": metadata.get("topics", TOPICS) if metadata else TOPICS,
        "provenance": _public_provenance(metadata),
    }


@app.get("/api/boards")
def board(
    response: Response,
    topic: str = "all",
    mode: str = "discovery",
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=512),
):
    response.headers["Cache-Control"] = "no-store"
    if topic not in TOPIC_IDS:
        raise HTTPException(422, "Unknown topic.")
    if mode not in MODES:
        raise HTTPException(422, "Unknown mode.")

    cursor_version, after = _decode_cursor(cursor, topic, mode) if cursor is not None else (None, None)
    index = _index()
    metadata = index.active()
    active_version = _version(metadata) if metadata else None
    # Continue a paged response against its original publication if the active pointer moves.
    version = cursor_version or active_version
    if cursor_version and cursor_version != active_version:
        metadata = index.metadata(cursor_version)
        if metadata is None:
            raise HTTPException(409, "This index version is no longer available. Restart the board.")
    items, next_key = [], None
    if version:
        try:
            items, next_key = index.page(metadata, topic, mode, limit, after)
        except ExpiredCursor as exc:
            raise HTTPException(409, "This index version is no longer available. Restart the board.") from exc

    metadata = metadata or {}
    return {
        "version": version,
        "generated_at": metadata.get("generated_at"),
        "topic": topic,
        "mode": mode,
        "items": items,
        "next_cursor": _encode_cursor(topic, mode, version, next_key) if next_key else None,
        "provenance": _public_provenance(metadata),
    }
