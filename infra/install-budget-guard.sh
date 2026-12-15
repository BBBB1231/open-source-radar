#!/bin/bash
# Install Radar's one-time local poweroff on the project's EC2 host.
# Before running, verify EC2 instanceInitiatedShutdownBehavior is set to stop.
set -euo pipefail

usage() {
    printf 'Usage: sudo bash %s YYYY-MM-DDTHH:MM:SSZ\n' "$0"
    printf '%s\n' 'Run on the Radar EC2 host after verifying instanceInitiatedShutdownBehavior is stop.'
    printf '%s\n' 'The deadline powers off the host. Storage and retained public IPv4 resources remain allocated.'
}

if [[ $# -eq 1 && $1 == --help ]]; then
    usage
    exit 0
fi
if [[ $# -ne 1 ]]; then
    usage >&2
    exit 1
fi
if (( EUID != 0 )); then
    printf '%s\n' 'Run the budget timer installer as root.' >&2
    exit 1
fi

deadline=$1
if [[ ! $deadline =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] ||
   ! epoch=$(date -u -d "$deadline" +%s) || (( epoch <= $(date -u +%s) )); then
    printf '%s\n' 'Provide a valid future UTC deadline in YYYY-MM-DDTHH:MM:SSZ format.' >&2
    exit 1
fi
calendar=$(date -u -d "@$epoch" '+%Y-%m-%d %H:%M:%S UTC')

staging=$(mktemp -d)
trap 'rm -f -- "$staging/radar-budget-stop.service" "$staging/radar-budget-stop.timer"; rmdir -- "$staging"' EXIT
cat > "$staging/radar-budget-stop.service" <<'EOF'
[Unit]
Description=Power off the Radar EC2 host at its budget deadline

[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl poweroff
EOF
cat > "$staging/radar-budget-stop.timer" <<EOF
[Unit]
Description=Schedule the one-time Radar host budget stop

[Timer]
OnCalendar=$calendar
AccuracySec=1s
Persistent=false
Unit=radar-budget-stop.service

[Install]
WantedBy=timers.target
EOF
install -m 0644 "$staging/radar-budget-stop.service" /etc/systemd/system/radar-budget-stop.service
install -m 0644 "$staging/radar-budget-stop.timer" /etc/systemd/system/radar-budget-stop.timer
systemctl daemon-reload
systemctl enable radar-budget-stop.timer
systemctl restart radar-budget-stop.timer
systemctl list-timers --all --no-pager radar-budget-stop.timer
