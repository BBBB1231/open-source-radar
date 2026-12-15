"""Temporarily burst the approved t3.medium, with a persistent automatic reset.

The existing project budget must cover CPU credits. At $0.05 per vCPU-hour,
two hours at full 2-vCPU utilization above the 0.4-vCPU baseline costs at most
$0.16 in surplus credits; reserve $0.20 including timing margin. This script
must run as root using the existing instance role, never a new credential.
"""
import argparse
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.exceptions import ClientError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("instance")
    parser.add_argument("--minutes", type=int, default=120)
    parser.add_argument("--within-approved-budget", action="store_true")
    args = parser.parse_args()
    if os.geteuid() != 0 or not args.within_approved_budget or not 1 <= args.minutes <= 120:
        raise SystemExit("Requires root, existing budget authorization, and at most 120 minutes")
    client = boto3.client("ec2", region_name="us-east-1")
    instance = client.describe_instances(InstanceIds=[args.instance])["Reservations"][0]["Instances"][0]
    if instance["InstanceType"] != "t3.medium" or not any(t["Key"] == "Project" and t["Value"] == "open-source-radar"
                                                          for t in instance.get("Tags", [])):
        raise SystemExit("Not the approved project instance")
    current = client.describe_instance_credit_specifications(InstanceIds=[args.instance])["InstanceCreditSpecifications"][0]
    if current["CpuCredits"] != "standard":
        raise SystemExit("Already outside Standard mode; inspect the existing guard rather than extend it")
    reset_spec = [{"InstanceId": args.instance, "CpuCredits": "standard"}]
    try:
        client.modify_instance_credit_specification(InstanceCreditSpecifications=reset_spec, DryRun=True)
        raise SystemExit("Unexpected permission-check response")
    except ClientError as error:
        if error.response["Error"]["Code"] != "DryRunOperation":
            raise
    reset = Path("/opt/radar/infra/reset-credits.py")
    reset.write_text("import boto3\nc=boto3.client('ec2',region_name='us-east-1')\n"
                     f"r=c.modify_instance_credit_specification(InstanceCreditSpecifications={reset_spec!r})\n"
                     "assert not r.get('UnsuccessfulInstanceCreditSpecifications'), r\nprint('Standard credit mode restored')\n")
    reset.chmod(0o644)
    deadline = datetime.now(timezone.utc) + timedelta(minutes=args.minutes)
    Path("/etc/systemd/system/radar-credit-reset.service").write_text(
        "[Unit]\nDescription=Restore Radar Standard CPU credits\nAfter=network-online.target\nWants=network-online.target\n"
        "[Service]\nType=oneshot\nExecStart=/opt/radar/.venv/bin/python /opt/radar/infra/reset-credits.py\n"
        "Restart=on-failure\nRestartSec=60\n")
    Path("/etc/systemd/system/radar-credit-reset.timer").write_text(
        "[Unit]\nDescription=Limit temporary Radar CPU bursting\n[Timer]\n"
        f"OnCalendar={deadline.strftime('%Y-%m-%d %H:%M:%S')} UTC\nPersistent=true\nAccuracySec=1s\n"
        "[Install]\nWantedBy=timers.target\n")
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "--now", "radar-credit-reset.timer"], check=True)
    subprocess.run(["systemctl", "is-active", "radar-credit-reset.timer"], check=True)
    result = client.modify_instance_credit_specification(
        InstanceCreditSpecifications=[{"InstanceId": args.instance, "CpuCredits": "unlimited"}])
    if result.get("UnsuccessfulInstanceCreditSpecifications"):
        raise RuntimeError(result["UnsuccessfulInstanceCreditSpecifications"])
    observed = client.describe_instance_credit_specifications(InstanceIds=[args.instance])["InstanceCreditSpecifications"][0]
    if observed["CpuCredits"] != "unlimited":
        raise RuntimeError("Burst mode not observed")
    record = {"started_at": datetime.now(timezone.utc).isoformat(), "reset_deadline": deadline.isoformat(),
              "minutes_limit": args.minutes, "mode": "unlimited", "credit_allowance_usd": 0.20,
              "automatic_reset": "Persistent systemd timer; retries reset on failure"}
    Path("/opt/radar/evidence/temporary-burst.json").write_text(json.dumps(record, indent=2))
    print(json.dumps(record))


if __name__ == "__main__":
    main()
