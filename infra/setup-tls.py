"""Configure trusted TLS for the approved demo EC2 public IPv4 address.

Run as root only AFTER explicit approval to expose ports 80/443 and accept the
current Let's Encrypt Subscriber Agreement. No email address is transmitted.
The certbot account and private keys stay root-owned on this EC2 host.
"""
import argparse
import ipaddress
import os
import subprocess
from pathlib import Path


def run(*args):
    subprocess.run(args, check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public_ip")
    parser.add_argument("--approved", action="store_true")
    args = parser.parse_args()
    ip = str(ipaddress.IPv4Address(args.public_ip))
    if not args.approved or os.geteuid() != 0:
        raise SystemExit("Requires root and explicit operator approval")
    # Renewal runs as root. Its interpreter must not have a parent writable by
    # the collector or web service, even if the venv's own files are root-owned.
    certbot_root = Path("/opt/radar-certbot")
    if certbot_root.exists() and (certbot_root.stat().st_uid != 0 or certbot_root.stat().st_mode & 0o022):
        raise SystemExit("Certbot installation must be root-owned and not group/world writable")
    run("python3.11", "-m", "venv", str(certbot_root))
    run(str(certbot_root / "bin/pip"), "install", "certbot>=5.4,<7")
    Path("/var/www/radar/.well-known/acme-challenge").mkdir(parents=True, exist_ok=True)
    prefix = """user nginx;
worker_processes auto;
error_log /var/log/nginx/error.log;
pid /run/nginx.pid;
events { worker_connections 1024; }
http {
  include /etc/nginx/mime.types;
  types_hash_max_size 2048;
  server_tokens off;
  limit_req_zone $binary_remote_addr zone=radar:10m rate=20r/s;
"""
    challenge = """
    location /.well-known/acme-challenge/ { root /var/www/radar; }
"""
    config = Path("/etc/nginx/nginx.conf")
    # Before issuance, port 80 serves ONLY ACME proofs, not application data.
    config.write_text(prefix + f"server {{ listen 80; server_name {ip};" + challenge +
                      "location / { return 404; } } }\n")
    run("nginx", "-t")
    run("systemctl", "enable", "--now", "nginx")
    run("systemctl", "reload", "nginx")
    run(str(certbot_root / "bin/certbot"), "certonly", "--non-interactive",
        "--agree-tos", "--register-unsafely-without-email", "--preferred-profile", "shortlived",
        "--webroot", "--webroot-path", "/var/www/radar", "--ip-address", ip,
        "--cert-name", "radar-ip", "--keep-until-expiring")
    config.write_text(prefix + f"""
  server {{
    listen 80;
    server_name {ip};
    {challenge}
    location / {{ return 308 https://{ip}$request_uri; }}
  }}
  server {{
    listen 443 ssl;
    server_name {ip};
    ssl_certificate /etc/letsencrypt/live/radar-ip/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/radar-ip/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
    add_header Referrer-Policy no-referrer always;
    add_header Content-Security-Policy "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'" always;
    client_max_body_size 1k;
    location / {{
      limit_except GET HEAD {{ deny all; }}
      limit_req zone=radar burst=40 nodelay;
      limit_req_status 429;
      proxy_pass http://127.0.0.1:8000;
      proxy_set_header Host $host;
      proxy_set_header X-Forwarded-Proto $scheme;
      proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
      proxy_connect_timeout 5s;
      proxy_read_timeout 15s;
    }}
  }}
}}
""")
    run("nginx", "-t")
    run("systemctl", "reload", "nginx")
    Path("/etc/systemd/system/radar-cert-renew.service").write_text("""[Unit]
Description=Renew Radar short-lived IP certificate
After=network-online.target
[Service]
Type=oneshot
ExecStart=/opt/radar-certbot/bin/certbot renew --quiet --deploy-hook "systemctl reload nginx"
""")
    Path("/etc/systemd/system/radar-cert-renew.timer").write_text("""[Unit]
Description=Check Radar certificate renewal every six hours while running
[Timer]
OnBootSec=5min
OnUnitActiveSec=6h
RandomizedDelaySec=5min
[Install]
WantedBy=timers.target
""")
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", "radar-cert-renew.timer")
    print(f"Configured https://{ip}; verify publicly before calling deployment complete")


if __name__ == "__main__":
    main()
