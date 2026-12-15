"""Stream EVERY downloaded GH Archive row; project, validate and deduplicate.

Raw gzip inputs are preserved in S3 when a bucket is supplied. The curated
dataset contains all valid event types, not a tiny WatchEvent input sample.
Only after ETL does the analytic query select the business-relevant event type.
Hourly manifests are checkpoints; incomplete coverage cannot become a ranking.
"""
import gzip
import hashlib
import json
import logging
import os
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from .common import atomic_json, utcnow

LOG = logging.getLogger(__name__)
SCHEMA = pa.schema([
    ("event_id", pa.string()), ("event_type", pa.string()),
    ("repo_id", pa.string()), ("repo_name", pa.string()),
    ("created_at", pa.string()),
])


def dates_between(start: str, end: str):
    current, last = date.fromisoformat(start), date.fromisoformat(end)
    if last < current:
        raise ValueError("End date precedes start date")
    while current <= last:
        yield current.isoformat()
        current += timedelta(days=1)


def sha256_file(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_hour(day: str, hour: int, destination: Path):
    date.fromisoformat(day)
    if hour not in range(24):
        raise ValueError("UTC hour must be 0..23")
    url = f"https://data.gharchive.org/{day}-{hour}.json.gz"
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_suffix(destination.suffix + ".part")
    # Retries restart a single hour: never append an unknown HTTP response body.
    for attempt in range(4):
        try:
            digest, count = hashlib.sha256(), 0
            with httpx.stream("GET", url, timeout=120, follow_redirects=True) as response:
                response.raise_for_status()
                expected = int(response.headers.get("content-length", "0"))
                with part.open("wb") as stream:
                    for chunk in response.iter_raw():
                        stream.write(chunk)
                        digest.update(chunk)
                        count += len(chunk)
                if expected and count != expected:
                    raise ValueError("HTTP Content-Length mismatch")
            if count == 0:
                raise ValueError("Empty archive")
            os.replace(part, destination)
            return {"url": url, "day": day, "hour": hour, "raw_bytes": count,
                    "sha256": digest.hexdigest(), "downloaded_at": utcnow()}
        except (httpx.HTTPError, OSError, ValueError):
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def transform_hour(raw: Path, output: Path, day: str):
    """Bounded-memory ETL. SQLite uniqueness catches repeated IDs in an hour.

Cross-hour duplicates are additionally removed by ROW_NUMBER in the analytic
query. The temporary sqlite file and row batches prevent a large in-memory set.
Corrupt/schema-invalid lines go to a quarantine file and fail publication.
"""
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(".parquet.part")
    seen_path = output.with_suffix(".seen.sqlite")
    quarantine = output.with_suffix(".quarantine.jsonl")
    if seen_path.exists():
        seen_path.unlink()  # Disposable per-attempt dedup state, never source data.
    connection = sqlite3.connect(seen_path)
    connection.execute("CREATE TABLE seen (id TEXT PRIMARY KEY) WITHOUT ROWID")
    connection.execute("PRAGMA synchronous=OFF")
    counts = {"input_rows": 0, "event_rows": 0, "duplicate_rows": 0,
              "quarantined_rows": 0, "watch_rows": 0}
    batch = []
    try:
        with gzip.open(raw, "rt", encoding="utf-8") as source, \
                pq.ParquetWriter(temporary, SCHEMA, compression="zstd") as writer, \
                quarantine.open("w") as rejected:
            for line in source:
                counts["input_rows"] += 1
                try:
                    event = json.loads(line)
                    repo = event["repo"]
                    event_id, repo_id = str(event["id"]), str(repo["id"])
                    created, kind, name = event["created_at"], event["type"], repo["name"]
                    timestamp = datetime.fromisoformat(created.replace("Z", "+00:00"))
                    if (not event_id.isdigit() or not repo_id.isdigit()
                            or timestamp.tzinfo is None
                            or not isinstance(kind, str) or not isinstance(name, str)):
                        raise ValueError("Invalid ID, date, type or repo name")
                except (KeyError, ValueError, TypeError, AttributeError) as error:
                    counts["quarantined_rows"] += 1
                    rejected.write(json.dumps({"line": counts["input_rows"],
                                               "error": str(error), "raw": line}) + "\n")
                    continue
                cursor = connection.execute("INSERT OR IGNORE INTO seen VALUES (?)", (event_id,))
                if cursor.rowcount == 0:
                    counts["duplicate_rows"] += 1
                    continue
                batch.append({"event_id": event_id, "event_type": kind,
                              "repo_id": repo_id, "repo_name": name, "created_at": created})
                counts["event_rows"] += 1
                counts["watch_rows"] += int(kind == "WatchEvent")
                # Fixed-size Arrow batches bound memory even when one hourly
                # gzip file expands into millions of JSON events.
                if len(batch) >= 25000:
                    writer.write_table(pa.Table.from_pylist(batch, schema=SCHEMA))
                    connection.commit()
                    batch.clear()
            if batch:
                writer.write_table(pa.Table.from_pylist(batch, schema=SCHEMA))
        if counts["quarantined_rows"]:
            raise ValueError(f"{counts['quarantined_rows']} invalid rows; quarantine requires review")
        if counts["input_rows"] == 0:
            raise ValueError("No events in source hour")
        os.replace(temporary, output)
        return {**counts, "parquet_bytes": output.stat().st_size,
                "parquet_sha256": sha256_file(output), "processed_at": utcnow()}
    finally:
        connection.close()
        if seen_path.exists():
            seen_path.unlink()


def ingest(start: str, end: str, root: Path, bucket: str | None = None,
           hours=range(24), remove_local_raw=False):
    s3 = None
    if bucket:
        import boto3
        s3 = boto3.client("s3")
    manifests = []
    for day in dates_between(start, end):
        for hour in hours:
            manifest_path = root / "manifests" / f"{day}-{hour:02d}.json"
            parquet = root / "curated" / f"event_date={day}" / f"hour-{hour:02d}.parquet"
            raw = root / "raw" / f"{day}-{hour}.json.gz"
            if manifest_path.exists():
                existing = json.loads(manifest_path.read_text())
                if (existing.get("status") == "complete" and parquet.exists()
                        and sha256_file(parquet) == existing.get("parquet_sha256")
                        and (not bucket or existing.get("bucket") == bucket)):
                    manifests.append(existing)
                    continue
            LOG.info("Ingesting %s hour %02d", day, hour)
            manifest = {"day": day, "hour": hour, "status": "started", "started_at": utcnow()}
            atomic_json(manifest_path, manifest)
            try:
                manifest.update(download_hour(day, hour, raw))
                manifest.update(transform_hour(raw, parquet, day))
                if s3:
                    raw_key = f"raw/gharchive/{day}/{raw.name}"
                    parquet_key = f"curated/events/event_date={day}/{parquet.name}"
                    s3.upload_file(str(raw), bucket, raw_key, ExtraArgs={
                        "ServerSideEncryption": "AES256", "Metadata": {"sha256": manifest["sha256"]}})
                    s3.upload_file(str(parquet), bucket, parquet_key,
                                   ExtraArgs={"ServerSideEncryption": "AES256"})
                    if s3.head_object(Bucket=bucket, Key=raw_key)["ContentLength"] != manifest["raw_bytes"]:
                        raise ValueError("S3 raw size verification failed")
                    manifest.update(bucket=bucket, raw_key=raw_key, parquet_key=parquet_key)
                manifest["status"] = "complete"
                atomic_json(manifest_path, manifest)
                if s3:
                    s3.upload_file(str(manifest_path), bucket, f"manifests/{manifest_path.name}")
                if remove_local_raw and s3:
                    raw.unlink()  # Verified source retained in private S3.
                manifests.append(manifest)
                LOG.info("Completed %s hour %02d: %s bytes / %s events", day, hour,
                         manifest["raw_bytes"], manifest["event_rows"])
            except Exception as error:
                manifest.update(status="failed", error=str(error))
                atomic_json(manifest_path, manifest)
                raise
    return manifests


def coverage(root: Path, start: str, end: str, require_gb=True):
    manifests = []
    for day in dates_between(start, end):
        for hour in range(24):
            path = root / "manifests" / f"{day}-{hour:02d}.json"
            if not path.exists():
                raise ValueError(f"Missing hour: {day}-{hour}; missing is not zero")
            record = json.loads(path.read_text())
            if record.get("status") != "complete":
                raise ValueError(f"Incomplete hour: {day}-{hour}")
            manifests.append(record)
    total = sum(m["raw_bytes"] for m in manifests)
    if require_gb and total <= 1_000_000_000:
        raise ValueError("Actual processed compressed input must exceed 1GB")
    return {"source": "GH Archive", "start_date": start, "end_date": end,
            "target_date": end, "raw_bytes": total, "raw_files": len(manifests),
            "event_rows": sum(m["event_rows"] for m in manifests),
            "coverage_complete": True}


def historical_sql(table: str, start: str, target: str):
    # Identifiers are validated by the caller; dates are ISO parsed here.
    date.fromisoformat(start)
    date.fromisoformat(target)
    return f"""WITH observed AS (
      SELECT event_id, repo_id, repo_name, event_date,
             ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY event_date, created_at, repo_id, repo_name) AS duplicate_rank
      FROM {table}
      WHERE event_date BETWEEN '{start}' AND '{target}' AND event_type = 'WatchEvent'
    ) SELECT repo_id, MAX(repo_name) AS repo_name, event_date, COUNT(*) AS observed_events
      FROM observed WHERE duplicate_rank = 1 GROUP BY repo_id, event_date ORDER BY repo_id, event_date"""


def replay_rows(aggregates, start="2023-02-01", target="2023-02-08"):
    span = (date.fromisoformat(target) - date.fromisoformat(start)).days
    if span < 1:
        raise ValueError("Replay requires baseline days before target")
    groups = {}
    for row in aggregates:
        identifier = str(row["repo_id"])
        value = groups.setdefault(identifier, {"repo_id": identifier, "full_name": row["repo_name"],
                                               "baseline": 0, "target": 0})
        if row["event_date"] == target:
            value["target"] += int(row["observed_events"])
            value["full_name"] = row["repo_name"]
        elif start <= row["event_date"] < target:
            value["baseline"] += int(row["observed_events"])
    result = []
    for value in groups.values():
        if value["target"] < 5:
            continue
        mean = value["baseline"] / span
        score = value["target"] / (1 + mean)
        result.append({"repo_id": value["repo_id"], "full_name": value["full_name"],
                       "url": "https://github.com/" + value["full_name"],
                       "description": "Historical public-event activity; repository may have moved or been removed.",
                       "language": None, "topics": [], "stars": None,
                       "score": round(score, 4), "score_label": "Relative observed activity",
                       "observed_at": target + "T23:59:59Z", "signals": {
                           "target_events": value["target"], "baseline_daily_mean": round(mean, 4),
                           "relative_activity": round(score, 4), "baseline_days": span}})
    return sorted(result, key=lambda r: (-r["score"], r["repo_id"]))[:1000]
