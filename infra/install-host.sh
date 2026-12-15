#!/bin/bash
# Run as root on the new Radar EC2 instance after extracting the reviewed source.
set -euo pipefail
cd /opt/radar
: "${RADAR_BUCKET:?Set the private project bucket}"
: "${RADAR_TABLE:=open-source-radar}"
dnf install -y python3.11 python3.11-pip nginx amazon-cloudwatch-agent
python3.11 -m venv /opt/radar/.venv
/opt/radar/.venv/bin/pip install --disable-pip-version-check '.[test]'
id radar-web >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin radar-web
mkdir -p data/logs evidence /var/log/radar
# Root-owned executable paths prevent a compromised app from replacing code
# later executed by SSM or a privileged maintenance job.
chown -R root:root /opt/radar
chown -R ec2-user:ec2-user /opt/radar/data
chown root:root /var/log/radar
chmod 755 /var/log/radar
touch /var/log/radar/web.log /var/log/radar/jobs.log
chmod 640 /var/log/radar/web.log /var/log/radar/jobs.log
cat > /etc/radar.env <<EOF
AWS_REGION=us-east-1
AWS_DEFAULT_REGION=us-east-1
RADAR_BUCKET=${RADAR_BUCKET}
RADAR_TABLE=${RADAR_TABLE}
RADAR_DATA=/opt/radar/data
PYTHONUNBUFFERED=1
EOF
chmod 600 /etc/radar.env
cat > /etc/systemd/system/radar-web.service <<'EOF'
[Unit]
Description=Open-Source Radar API and frontend
After=network-online.target
Wants=network-online.target
[Service]
User=radar-web
WorkingDirectory=/opt/radar
EnvironmentFile=/etc/radar.env
ExecStart=/opt/radar/.venv/bin/python -m uvicorn radar.web:app --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/log/radar
StandardOutput=append:/var/log/radar/web.log
StandardError=append:/var/log/radar/web.log
[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/radar-daily.service <<'EOF'
[Unit]
Description=Collect and publish a complete Radar snapshot
After=network-online.target
[Service]
Type=oneshot
User=ec2-user
WorkingDirectory=/opt/radar
EnvironmentFile=/etc/radar.env
ExecStart=/opt/radar/.venv/bin/python -m radar.jobs
NoNewPrivileges=true
StandardOutput=append:/var/log/radar/jobs.log
StandardError=append:/var/log/radar/jobs.log
EOF
cat > /etc/systemd/system/radar-daily.timer <<'EOF'
[Unit]
Description=Daily collection while the Learner Lab EC2 host is available
[Timer]
OnCalendar=*-*-* 14:00:00 UTC
Persistent=true
RandomizedDelaySec=120
[Install]
WantedBy=timers.target
EOF
# Timer is deliberately enabled AFTER the first complete historical publication.
cat > /opt/radar/infra/cloudwatch-agent.json <<'EOF'
{
  "agent": {"run_as_user": "root"},
  "logs": {"logs_collected": {"files": {"collect_list": [
    {"file_path": "/var/log/radar/web.log", "log_group_name": "/radar/web", "log_stream_name": "{instance_id}", "retention_in_days": 7},
    {"file_path": "/var/log/radar/jobs.log", "log_group_name": "/radar/jobs", "log_stream_name": "{instance_id}", "retention_in_days": 7},
    {"file_path": "/opt/radar/data/logs/jobs.log", "log_group_name": "/radar/jobs", "log_stream_name": "{instance_id}-backfill", "retention_in_days": 7}
  ]}}}
}
EOF
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl \
  -a fetch-config -m ec2 -s -c file:/opt/radar/infra/cloudwatch-agent.json
systemctl daemon-reload
systemctl enable --now radar-web
curl --retry 10 --retry-delay 2 --retry-connrefused --fail --silent http://127.0.0.1:8000/health
