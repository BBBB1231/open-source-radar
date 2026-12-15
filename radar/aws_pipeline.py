"""AWS query and publication boundary: immutable data first, pointer last."""
import json
import re
import random
import time
import uuid
from decimal import Decimal
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Key

from .common import atomic_json, utcnow
from .history import coverage, dates_between, historical_sql, replay_rows

TOPICS = [{"id": k, "label": label} for k, label in [
    ("all", "All signals"), ("ai-agents", "AI agents"), ("rag", "RAG"),
    ("mcp", "MCP"), ("developer-tools", "Developer tools")]]


def identifier(value):
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", value):
        raise ValueError("Unsafe SQL identifier")
    return value


def query(sql, bucket, database="radar", workgroup="radar", timeout=900):
    client = boto3.client("athena")
    request = client.start_query_execution(
        QueryString=sql, QueryExecutionContext={"Database": identifier(database)},
        WorkGroup=workgroup, ResultConfiguration={"OutputLocation": f"s3://{bucket}/query-results/"})
    query_id = request["QueryExecutionId"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = client.get_query_execution(QueryExecutionId=query_id)["QueryExecution"]
        state = result["Status"]["State"]
        if state == "SUCCEEDED":
            rows, columns = [], None
            # Athena results can exceed one response page; consuming every
            # page is essential to avoid silently ranking a truncated cohort.
            for page in client.get_paginator("get_query_results").paginate(QueryExecutionId=query_id):
                for row in page["ResultSet"]["Rows"]:
                    values = [field.get("VarCharValue") for field in row["Data"]]
                    if columns is None:
                        columns = values
                    else:
                        rows.append(dict(zip(columns, values)))
            return rows, {"query_id": query_id, "scan_bytes": result.get("Statistics", {}).get("DataScannedInBytes", 0),
                          "sql": sql, "status": state}
        if state in {"FAILED", "CANCELLED"}:
            raise RuntimeError(f"Athena {query_id}: {result['Status']}")
        time.sleep(2)
    client.stop_query_execution(QueryExecutionId=query_id)
    raise TimeoutError(f"Athena query timed out: {query_id}")


def historical_aws(root: Path, bucket: str, start="2023-02-01", target="2023-02-08",
                   database="radar", workgroup="radar"):
    provenance = coverage(root, start, target)
    s3 = boto3.client("s3")
    expected_daily = {}
    # Require completed uploads for every expected hour, not local-only manifests.
    for day in dates_between(start, target):
        for hour in range(24):
            manifest = json.loads((root / "manifests" / f"{day}-{hour:02d}.json").read_text())
            if manifest.get("bucket") != bucket or not manifest.get("parquet_key"):
                raise ValueError(f"Missing S3 coverage for {day}-{hour}")
            raw = s3.head_object(Bucket=bucket, Key=manifest["raw_key"])
            curated = s3.head_object(Bucket=bucket, Key=manifest["parquet_key"])
            if (raw["ContentLength"] != manifest["raw_bytes"]
                    or raw.get("Metadata", {}).get("sha256") != manifest["sha256"]
                    or curated["ContentLength"] != manifest["parquet_bytes"]):
                raise ValueError(f"S3 object differs from manifest for {day}-{hour}")
            expected_daily[day] = expected_daily.get(day, 0) + manifest["event_rows"]
    database = identifier(database)
    query(f"CREATE DATABASE IF NOT EXISTS {database}", bucket, "default", workgroup)
    ddl = f"""CREATE EXTERNAL TABLE IF NOT EXISTS {database}.events (
        event_id string, event_type string, repo_id string, repo_name string, created_at string
      ) PARTITIONED BY (event_date string) STORED AS PARQUET
      LOCATION 's3://{bucket}/curated/events/'"""
    query(ddl, bucket, database, workgroup)
    for day in dates_between(start, target):
        query(f"ALTER TABLE {database}.events ADD IF NOT EXISTS PARTITION (event_date='{day}') "
              f"LOCATION 's3://{bucket}/curated/events/event_date={day}/'", bucket, database, workgroup)
    counts, count_evidence = query(f"SELECT event_date, COUNT(*) AS rows_read FROM {database}.events "
                                   f"WHERE event_date BETWEEN '{start}' AND '{target}' GROUP BY event_date",
                                   bucket, database, workgroup)
    observed_daily = {r["event_date"]: int(r["rows_read"]) for r in counts}
    # Storage presence alone is insufficient: reconcile the rows actually
    # visible through the catalog before using them in the historical ranking.
    if observed_daily != expected_daily:
        raise ValueError("Athena input row totals do not match ETL manifests; refusing partial replay")
    rows, evidence = query(historical_sql(f"{database}.events", start, target), bucket, database, workgroup)
    atomic_json(root / "evidence" / f"athena-{evidence['query_id']}.json", evidence)
    provenance.update(evidence, coverage_query_id=count_evidence["query_id"], daily_input_rows=observed_daily)
    replay = replay_rows(rows, start, target)
    if not replay:
        raise ValueError("Empty historical result; refusing publication")
    return replay, provenance


def historical_local(root: Path, start="2023-02-01", target="2023-02-08"):
    """Same analytic SQL for a local integration check, explicitly not Athena."""
    import duckdb
    provenance = coverage(root, start, target)
    connection = duckdb.connect()
    files = str(root / "curated" / "event_date=*" / "*.parquet").replace("'", "''")
    connection.execute(f"CREATE VIEW events AS SELECT * EXCLUDE(event_date), "
                       f"CAST(event_date AS VARCHAR) AS event_date FROM read_parquet('{files}', hive_partitioning=true)")
    cursor = connection.execute(historical_sql("events", start, target))
    names = [d[0] for d in cursor.description]
    rows = [dict(zip(names, row)) for row in cursor.fetchall()]
    connection.close()
    provenance["query_engine"] = "DuckDB local validation; not an AWS query"
    return replay_rows(rows, start, target), provenance


def new_index(boards, provenance):
    return {"version": uuid.uuid4().hex, "generated_at": utcnow(), "topics": TOPICS,
            "boards": boards, "provenance": provenance}


def publish_dynamo(index, table_name):
    table = boto3.resource("dynamodb").Table(table_name)
    previous = table.get_item(Key={"pk": "control", "sk": "active"}, ConsistentRead=True).get("Item")
    version = index["version"]
    # Every writer creates a unique version; never mutate a live board.
    serialized = json.loads(json.dumps(index, allow_nan=False), parse_float=Decimal)
    expected = {}
    requests = []
    for board, rows in serialized["boards"].items():
        topic, mode = board.split(":", 1)
        pk = f"v#{version}#t#{topic}#m#{mode}"
        expected[pk] = len(rows)
        for rank, row in enumerate(rows, 1):
            requests.append({"PutRequest": {"Item": {**row, "pk": pk, "sk": f"{rank:08d}#{row['repo_id']}"}}})
    for offset in range(0, len(requests), 25):
        pending = {table_name: requests[offset:offset + 25]}
        for attempt in range(10):
            response = table.meta.client.batch_write_item(RequestItems=pending)
            pending = response.get("UnprocessedItems", {})
            if not any(pending.values()):
                break
            time.sleep(min(15, 0.25 * 2 ** attempt) + random.random() * 0.25)
        else:
            raise RuntimeError("DynamoDB unprocessed writes remain; active version unchanged")
    for pk, count in expected.items():
        actual, cursor = 0, None
        while True:
            params = {"KeyConditionExpression": Key("pk").eq(pk), "ConsistentRead": True, "Select": "COUNT"}
            if cursor:
                params["ExclusiveStartKey"] = cursor
            result = table.query(**params)
            actual += result["Count"]
            cursor = result.get("LastEvaluatedKey")
            if not cursor:
                break
        if actual != count:
            raise ValueError("Version row count mismatch: keeping last good pointer")
    metadata = {k: serialized[k] for k in ["version", "generated_at", "topics", "provenance"]}
    # Save version metadata too, so pinned pagination can retain its provenance.
    table.put_item(Item={"pk": "version", "sk": version, **metadata},
                   ConditionExpression="attribute_not_exists(pk)")
    values = {":v": version, ":g": metadata["generated_at"], ":t": metadata["topics"], ":p": metadata["provenance"]}
    condition = "attribute_not_exists(#v)"
    if previous:
        condition = "#v = :previous"
        values[":previous"] = previous["version"]
    table.update_item(Key={"pk": "control", "sk": "active"},
                      UpdateExpression="SET #v=:v, generated_at=:g, topics=:t, provenance=:p",
                      ConditionExpression=condition, ExpressionAttributeNames={"#v": "version"},
                      ExpressionAttributeValues=values)
    return {"version": version, "rows": sum(expected.values()), "boards": len(expected)}
