"""Verify publication rejection and same-version web process recovery on EC2.

Run as root from the deployed project with /etc/radar.env exported, after the
first successful publication. The rejection cases use temporary local files.
This measures recovery from a planned application-service restart on one host.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

import boto3
import httpx
from botocore.config import Config

from radar.common import atomic_json


PROJECT = Path(__file__).resolve().parents[1]
SERVICE = "radar-web.service"
LOOPBACK = "http://127.0.0.1:8000"
RECOVERY_SECONDS = 30


class VerificationFailed(Exception):
    """A recovery acceptance requirement was not met."""


def require(condition, message):
    if not condition:
        raise VerificationFailed(message)


def active_pointer(table):
    return table.get_item(Key={"pk": "control", "sk": "active"}, ConsistentRead=True).get("Item")


def check_rejection(directory, table, table_name, initial, expected, evidence):
    result = subprocess.run(
        [sys.executable, "-m", "radar.cli", "--data", str(directory), "publish", "--table", table_name],
        cwd=PROJECT, capture_output=True, text=True, timeout=15, check=False,
    )
    evidence.update({
        "exit_code": result.returncode,
        "expected_rejection_seen": expected in result.stderr.splitlines(),
        "active_pointer_unchanged": active_pointer(table) == initial,
        "temporary_index_absent": not (directory / "index.json").exists(),
    })
    require(result.returncode != 0 and evidence["expected_rejection_seen"],
            "Publication command did not return the expected rejection.")
    require(evidence["active_pointer_unchanged"] and evidence["temporary_index_absent"],
            "Publication rejection did not preserve the active pointer and temporary directory.")


def readiness(client, version, deadline):
    def read(path, **options):
        remaining = deadline - time.monotonic()
        require(remaining > 0, "The loopback readiness deadline expired.")
        response = client.get(path, timeout=min(remaining, 1.5), **options)
        response.raise_for_status()
        data = response.json()
        require(isinstance(data, dict), "A loopback endpoint returned invalid JSON.")
        return data

    require(read("/health").get("status") == "ok", "Loopback health is unavailable.")
    status = read("/api/status")
    require(status.get("ready") is True and status.get("status") == "ready"
            and status.get("source") == "dynamodb" and status.get("version") == version,
            "Loopback status is not ready on the original DynamoDB version.")
    boards = {}
    for mode in ("discovery", "historical"):
        board = read("/api/boards", params={"topic": "all", "mode": mode, "limit": 1})
        items = board.get("items")
        require(board.get("version") == version and isinstance(items, list) and bool(items),
                f"The {mode} board is unavailable on the original version.")
        boards[mode] = {"version": version, "sample_rows": len(items)}
    require(time.monotonic() <= deadline, "The loopback readiness deadline expired.")
    return {"health": "ok", "status": "ready", "version": version, "boards": boards}


def service_pid():
    result = subprocess.run(
        ["systemctl", "show", "--property=MainPID", "--value", SERVICE],
        capture_output=True, text=True, timeout=5, check=False,
    )
    pid = result.stdout.strip()
    require(result.returncode == 0 and pid.isdecimal() and int(pid) > 0,
            "Could not verify the Radar web service process.")
    return pid


def restart_and_verify(client, version, report):
    before = service_pid()
    started = time.monotonic()
    deadline = started + RECOVERY_SECONDS
    result = subprocess.run(
        ["systemctl", "restart", SERVICE], capture_output=True, timeout=RECOVERY_SECONDS, check=False,
    )
    report["restart_command_seconds"] = round(time.monotonic() - started, 3)
    require(result.returncode == 0, "The Radar web service restart failed.")
    report["readiness_attempts"] = 0
    while time.monotonic() < deadline:
        report["readiness_attempts"] += 1
        try:
            recovered = readiness(client, version, deadline)
        except (VerificationFailed, httpx.HTTPError, ValueError):
            time.sleep(max(0, min(0.25, deadline - time.monotonic())))
        else:
            report["elapsed_until_ready_seconds"] = round(time.monotonic() - started, 3)
            report["loopback"] = recovered
            report["process_replaced"] = service_pid() != before
            require(report["process_replaced"], "The Radar web service retained the original process.")
            return
    raise VerificationFailed("Radar did not serve both original-version boards within 30 seconds of restart.")


def verify(report):
    require(os.geteuid() == 0, "Run the verification as root on the Radar EC2 host.")
    table_name = os.environ.get("RADAR_TABLE")
    require(bool(table_name), "Export the Radar host environment before running verification.")
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    table = boto3.resource("dynamodb", region_name=region, config=Config(
        connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 2},
    )).Table(table_name)
    initial = active_pointer(table)
    version = initial.get("version") if initial else None
    require(isinstance(version, str) and bool(version), "A published DynamoDB version is required.")
    report["initial_version"] = version

    with httpx.Client(base_url=LOOPBACK, trust_env=False) as client:
        report["preflight"] = readiness(client, version, time.monotonic() + 10)
        with tempfile.TemporaryDirectory(prefix="radar-recovery-") as temporary:
            directory = Path(temporary)
            hold = directory / "publish-hold"
            hold.touch()
            check_rejection(directory, table, table_name, initial, "Publication temporarily held for validation",
                            report["simulations"].setdefault("publication_hold", {}))
            hold.unlink()
            when = datetime.now(UTC)
            filename = when.strftime("%Y%m%dT%H%M%S%fZ.json")
            atomic_json(directory / "snapshots" / filename, {
                "complete": False, "collected_at": when.isoformat(), "repositories": [],
            })
            check_rejection(directory, table, table_name, initial, "Latest snapshot incomplete: active version unchanged",
                            report["simulations"].setdefault("incomplete_snapshot", {}))
        restart_and_verify(client, version, report["recovery"])

    report["recovery"]["active_pointer_unchanged"] = active_pointer(table) == initial
    require(report["recovery"]["active_pointer_unchanged"], "The active pointer changed during process recovery.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {
        "started_at": datetime.now(UTC).isoformat(),
        "scope": "Two simulated publication rejections using temporary local data, followed by a planned "
                 "radar-web process restart on the same EC2 host. Loopback timing covers restart through ready "
                 "boards. VM failover, public network failover, and sustained availability were outside this check.",
        "simulations": {}, "recovery": {}, "passed": False,
    }
    try:
        verify(report)
    except VerificationFailed as error:
        report["failure"] = str(error)
    except Exception as error:
        # SDK and subprocess errors can include resource names or environment data.
        report["failure"] = f"Verification interrupted ({type(error).__name__})."
    else:
        report["passed"] = True
    report["completed_at"] = datetime.now(UTC).isoformat()
    atomic_json(args.output, report)
    print(json.dumps(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
