"""Verify archive normalization, deduplication, manifest coverage and historical scoring."""

import gzip
import json

import pyarrow.parquet as pq
import pytest

from radar.history import coverage, historical_sql, replay_rows, transform_hour


def test_streams_all_types_deduplicates_and_projects(tmp_path):
    raw = tmp_path / "hour.gz"
    events = [{"id": str(i), "type": kind, "repo": {"id": 1, "name": "owner/repo"},
               "created_at": "2023-02-08T12:00:00Z", "actor": {"email": "not-retained"}}
              for i, kind in enumerate(["PushEvent", "WatchEvent", "PullRequestEvent"], 1)]
    with gzip.open(raw, "wt") as stream:
        for event in events + events[:1]:
            stream.write(json.dumps(event) + "\n")
    out = tmp_path / "hour.parquet"
    report = transform_hour(raw, out, "2023-02-08")
    assert report["input_rows"] == 4
    assert report["event_rows"] == 3
    assert report["duplicate_rows"] == 1
    assert report["watch_rows"] == 1
    assert "actor" not in pq.read_table(out).column_names


def test_corrupt_hour_cannot_publish(tmp_path):
    raw = tmp_path / "hour.gz"
    with gzip.open(raw, "wt") as stream:
        stream.write('{"bad":true}\n')
    out = tmp_path / "hour.parquet"
    with pytest.raises(ValueError, match="invalid rows"):
        transform_hour(raw, out, "2023-02-08")
    assert not out.exists()
    assert out.with_suffix(".quarantine.jsonl").exists()


def test_missing_hour_is_not_zero(tmp_path):
    with pytest.raises(ValueError, match="Missing hour"):
        coverage(tmp_path, "2023-02-01", "2023-02-08")


def test_replay_uses_seven_full_days_and_minimum_events():
    rows = [{"repo_id": "1", "repo_name": "x/y", "event_date": "2023-02-01", "observed_events": 14},
            {"repo_id": "1", "repo_name": "x/y", "event_date": "2023-02-08", "observed_events": 9},
            {"repo_id": "2", "repo_name": "x/z", "event_date": "2023-02-08", "observed_events": 4}]
    # Four target events fall below the cutoff. The other row gets a ratio of 9 / (1 + 14 / 7).
    result = replay_rows(rows)
    assert len(result) == 1
    assert result[0]["score"] == 3
    assert result[0]["stars"] is None
    assert result[0]["signals"]["baseline_days"] == 7


# A repeated ID can survive hour-local deduplication when delivery crosses a partition.
def test_cross_day_duplicate_event_id_is_counted_once():
    import duckdb
    connection = duckdb.connect()
    connection.execute("CREATE TABLE events (event_id VARCHAR, repo_id VARCHAR, repo_name VARCHAR, "
                       "event_date VARCHAR, event_type VARCHAR, created_at VARCHAR)")
    connection.executemany("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?)", [
        ("1", "9", "old/name", "2023-02-07", "WatchEvent", "2023-02-07T22:00:00Z"),
        ("1", "9", "new/name", "2023-02-08", "WatchEvent", "2023-02-07T22:00:00Z"),
        ("2", "9", "new/name", "2023-02-08", "WatchEvent", "2023-02-08T01:00:00Z")])
    result = connection.execute(historical_sql("events", "2023-02-01", "2023-02-08")).fetchall()
    assert sum(row[3] for row in result) == 2
    assert [row[3] for row in result if row[2] == "2023-02-08"] == [1]


# Source event time and the hour of delivery may differ. The replay follows its input archive.
def test_late_event_remains_in_observed_archive_partition(tmp_path):
    raw = tmp_path / "hour.gz"
    event = {"id": "3", "type": "WatchEvent", "repo": {"id": 9, "name": "x/y"},
             "created_at": "2023-02-07T23:59:59Z"}
    with gzip.open(raw, "wt") as stream:
        stream.write(json.dumps(event) + "\n")
    result = transform_hour(raw, tmp_path / "hour.parquet", "2023-02-08")
    assert result["event_rows"] == 1
