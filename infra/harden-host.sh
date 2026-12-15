#!/bin/bash
# Migrate an existing project host to the same ownership model as install-host.
# Keeps the running root backfill's original log path collected until it ends.
set -euo pipefail
test "$(id -u)" -eq 0
id radar-web >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin radar-web
chown -R root:root /opt/radar
chown -R ec2-user:ec2-user /opt/radar/data
install -d -o root -g root -m 755 /var/log/radar
touch /var/log/radar/web.log /var/log/radar/jobs.log
chown root:root /var/log/radar/web.log /var/log/radar/jobs.log
chmod 640 /var/log/radar/web.log /var/log/radar/jobs.log
python3.11 - <<'PY'
import json
from pathlib import Path
for unit in ("radar-web", "radar-daily"):
    path = Path(f"/etc/systemd/system/{unit}.service")
    value = path.read_text().replace("/opt/radar/data/logs/", "/var/log/radar/")
    if unit == "radar-web":
        value = value.replace("User=ec2-user", "User=radar-web")
        value = value.replace("ReadWritePaths=/opt/radar/data", "ReadWritePaths=/var/log/radar")
    path.write_text(value)
path = Path("/opt/radar/infra/cloudwatch-agent.json")
config = json.loads(path.read_text())
files = config["logs"]["logs_collected"]["files"]["collect_list"]
for item in files:
    if not item["log_stream_name"].endswith("-backfill"):
        item["file_path"] = item["file_path"].replace("/opt/radar/data/logs/", "/var/log/radar/")
if not any(item["log_stream_name"].endswith("-backfill") for item in files):
    files.append({"file_path": "/opt/radar/data/logs/jobs.log", "log_group_name": "/radar/jobs",
                  "log_stream_name": "{instance_id}-backfill", "retention_in_days": 7})
path.write_text(json.dumps(config, indent=2))
PY
systemctl daemon-reload
systemctl restart radar-web
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl \
  -a fetch-config -m ec2 -s -c file:/opt/radar/infra/cloudwatch-agent.json
curl --retry 10 --retry-delay 2 --retry-connrefused --fail --silent http://127.0.0.1:8000/health
