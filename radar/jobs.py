"""Scheduled collection with a process lock and observable success/failure."""
import fcntl
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import boto3

LOG = logging.getLogger(__name__)


def emit(name, value, unit="Count"):
    try:
        boto3.client("cloudwatch").put_metric_data(Namespace="OpenSourceRadar", MetricData=[{
            "MetricName": name, "Value": value, "Unit": unit,
            "Dimensions": [{"Name": "Project", "Value": "open-source-radar"}]}])
    except Exception:
        # A telemetry outage must not relabel a successful data publication.
        LOG.exception("CloudWatch metric delivery failed: %s", name)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    root = Path(os.getenv("RADAR_DATA", "/opt/radar/data"))
    root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with (root / "daily.lock").open("w") as lock:
        # Nonblocking locking prevents an overlapping timer/manual invocation
        # from writing snapshots or advancing the active version concurrently.
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            LOG.info("Another collection is already running")
            return
        try:
            # Publish is reached only after collection exits successfully; its
            # own completeness checks provide a second boundary before DynamoDB.
            for command in ("discover", "publish"):
                subprocess.run([sys.executable, "-m", "radar.cli", "--data", str(root), command], check=True)
        except Exception:
            LOG.exception("RADAR_JOB_FAILED")
            emit("JobFailure", 1)
            raise
        LOG.info("Daily collection and version publication succeeded")
        emit("CollectionSuccess", 1)
        emit("JobDuration", time.monotonic() - started, "Seconds")


if __name__ == "__main__":
    main()
