locals {
  internal_alb_ip = "10.20.0.10"

  bastion_startup_script = <<-EOT
#!/usr/bin/env bash
set -euo pipefail

cat <<'EOF' > /usr/local/bin/milewise_iap_proxy.py
#!/usr/bin/env python3
"""Zero-dependency OIDC-injecting reverse proxy for Cloud Run behind an Internal ALB."""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

INTERNAL_ALB_IP = os.environ["INTERNAL_ALB_IP"]
CLOUD_RUN_URL = os.environ["CLOUD_RUN_URL"].rstrip("/")
CLOUD_RUN_HOST = urllib.parse.urlparse(CLOUD_RUN_URL).netloc
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8080"))

HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
})

_TOKEN_LOCK = threading.Lock()
_CACHED_TOKEN = ""
_TOKEN_EXPIRY = 0.0


def _decode_exp(jwt_token: str) -> float:
    parts = jwt_token.split(".")
    if len(parts) != 3:
        return time.time() + 1800.0
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return float(claims.get("exp", time.time() + 1800.0))
    except Exception:
        return time.time() + 1800.0


def get_id_token() -> str:
    global _CACHED_TOKEN, _TOKEN_EXPIRY
    now = time.time()
    with _TOKEN_LOCK:
        if _CACHED_TOKEN and now < (_TOKEN_EXPIRY - 120.0):
            return _CACHED_TOKEN
        encoded_aud = urllib.parse.quote(CLOUD_RUN_URL, safe="")
        url = (
            "http://metadata.google.internal/computeMetadata/v1/"
            f"instance/service-accounts/default/identity?audience={encoded_aud}&format=full"
        )
        req = urllib.request.Request(url, headers={"Metadata-Flavor": "Google"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            token = resp.read().decode("utf-8").strip()
        _CACHED_TOKEN = token
        _TOKEN_EXPIRY = _decode_exp(token)
        return token


class IapOidcProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:
        sys.stdout.write(f"[milewise-iap-proxy] {self.address_string()} - {format % args}\n")
        sys.stdout.flush()

    def _forward(self) -> None:
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = 0
        body = self.rfile.read(content_length) if content_length > 0 else None

        try:
            id_token = get_id_token()
        except Exception as exc:
            err = f"Failed to fetch OIDC identity token: {exc}".encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(err)
            return

        fwd_headers: dict[str, str] = {}
        for key, value in self.headers.items():
            low = key.lower()
            if low in HOP_BY_HOP_HEADERS or low in {
                "host",
                "authorization",
                "x-serverless-authorization",
                "content-length",
            }:
                continue
            fwd_headers[key] = value

        fwd_headers["Host"] = CLOUD_RUN_HOST
        fwd_headers["Authorization"] = f"Bearer {id_token}"
        fwd_headers["X-Serverless-Authorization"] = f"Bearer {id_token}"
        if body is not None:
            fwd_headers["Content-Length"] = str(len(body))

        conn = http.client.HTTPConnection(INTERNAL_ALB_IP, 80, timeout=120)
        try:
            conn.request(self.command, self.path, body=body, headers=fwd_headers)
            upstream = conn.getresponse()
            resp_body = upstream.read()
            self.send_response(upstream.status, upstream.reason)
            for key, value in upstream.getheaders():
                low = key.lower()
                if low in HOP_BY_HOP_HEADERS or low == "content-length":
                    continue
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            if self.command != "HEAD" and resp_body:
                self.wfile.write(resp_body)
        except Exception as exc:
            err = f"Upstream ALB error: {exc}".encode("utf-8")
            self.send_response(502)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(err)
        finally:
            conn.close()

    def do_GET(self) -> None:
        self._forward()

    def do_HEAD(self) -> None:
        self._forward()

    def do_POST(self) -> None:
        self._forward()

    def do_PUT(self) -> None:
        self._forward()

    def do_PATCH(self) -> None:
        self._forward()

    def do_DELETE(self) -> None:
        self._forward()

    def do_OPTIONS(self) -> None:
        self._forward()


def main() -> None:
    server = http.server.ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), IapOidcProxyHandler)
    server.daemon_threads = True
    sys.stdout.write(
        f"[milewise-iap-proxy] listening on 0.0.0.0:{LISTEN_PORT} -> "
        f"{INTERNAL_ALB_IP}:80 ({CLOUD_RUN_URL})\n"
    )
    sys.stdout.flush()
    server.serve_forever()


if __name__ == "__main__":
    main()
EOF
chmod 0755 /usr/local/bin/milewise_iap_proxy.py

cat <<'EOF' > /etc/systemd/system/milewise-iap-proxy.service
[Unit]
Description=MileWise IAP OIDC Reverse Proxy
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
Environment=INTERNAL_ALB_IP=${local.internal_alb_ip}
Environment=CLOUD_RUN_URL=${google_cloud_run_v2_service.dashboard.uri}
Environment=LISTEN_PORT=8080
ExecStart=/usr/bin/python3 /usr/local/bin/milewise_iap_proxy.py
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now milewise-iap-proxy.service
EOT
}

resource "google_compute_network" "milewise" {
  count                   = var.enable_internal_access ? 1 : 0
  project                 = var.project_id
  name                    = "milewise-vpc"
  auto_create_subnetworks = false
  routing_mode            = "REGIONAL"
  depends_on              = [google_project_service.enabled]
}

resource "google_compute_subnetwork" "workload" {
  count                    = var.enable_internal_access ? 1 : 0
  project                  = var.project_id
  name                     = "milewise-workload-subnet"
  region                   = var.region
  network                  = google_compute_network.milewise[0].id
  ip_cidr_range            = "10.20.0.0/24"
  private_ip_google_access = true
}

resource "google_compute_subnetwork" "proxy_only" {
  count         = var.enable_internal_access ? 1 : 0
  project       = var.project_id
  name          = "milewise-proxy-only-subnet"
  region        = var.region
  network       = google_compute_network.milewise[0].id
  ip_cidr_range = "10.20.1.0/24"
  purpose       = "REGIONAL_MANAGED_PROXY"
  role          = "ACTIVE"
}

resource "google_compute_firewall" "iap_to_bastion" {
  count         = var.enable_internal_access ? 1 : 0
  project       = var.project_id
  name          = "milewise-allow-iap-bastion"
  network       = google_compute_network.milewise[0].id
  direction     = "INGRESS"
  source_ranges = ["35.235.240.0/20"]
  target_tags   = ["milewise-bastion"]

  allow {
    protocol = "tcp"
    ports    = ["22", "8080"]
  }
}

resource "google_compute_address" "internal_alb" {
  count        = var.enable_internal_access ? 1 : 0
  project      = var.project_id
  name         = "milewise-internal-alb-ip"
  region       = var.region
  subnetwork   = google_compute_subnetwork.workload[0].id
  address_type = "INTERNAL"
  address      = local.internal_alb_ip
  purpose      = "SHARED_LOADBALANCER_VIP"
}

resource "google_compute_region_network_endpoint_group" "dashboard" {
  count                 = var.enable_internal_access ? 1 : 0
  project               = var.project_id
  name                  = "milewise-dashboard-neg"
  region                = var.region
  network_endpoint_type = "SERVERLESS"

  cloud_run {
    service = google_cloud_run_v2_service.dashboard.name
  }

  depends_on = [google_project_service.enabled]
}

resource "google_compute_region_backend_service" "dashboard" {
  count                 = var.enable_internal_access ? 1 : 0
  project               = var.project_id
  name                  = "milewise-dashboard-backend"
  region                = var.region
  protocol              = "HTTP"
  load_balancing_scheme = "INTERNAL_MANAGED"

  backend {
    group           = google_compute_region_network_endpoint_group.dashboard[0].id
    balancing_mode  = "UTILIZATION"
    capacity_scaler = 1.0
  }
}

resource "google_compute_region_url_map" "dashboard" {
  count           = var.enable_internal_access ? 1 : 0
  project         = var.project_id
  name            = "milewise-dashboard-urlmap"
  region          = var.region
  default_service = google_compute_region_backend_service.dashboard[0].id
}

resource "google_compute_region_target_http_proxy" "dashboard" {
  count   = var.enable_internal_access ? 1 : 0
  project = var.project_id
  name    = "milewise-dashboard-http-proxy"
  region  = var.region
  url_map = google_compute_region_url_map.dashboard[0].id
}

resource "google_compute_forwarding_rule" "dashboard" {
  count                 = var.enable_internal_access ? 1 : 0
  project               = var.project_id
  name                  = "milewise-dashboard-ilb"
  region                = var.region
  ip_protocol           = "TCP"
  load_balancing_scheme = "INTERNAL_MANAGED"
  port_range            = "80"
  target                = google_compute_region_target_http_proxy.dashboard[0].id
  network               = google_compute_network.milewise[0].id
  subnetwork            = google_compute_subnetwork.workload[0].id
  ip_address            = google_compute_address.internal_alb[0].address

  depends_on = [google_compute_subnetwork.proxy_only]
}

resource "google_service_account" "bastion" {
  count        = var.enable_internal_access ? 1 : 0
  project      = var.project_id
  account_id   = "milewise-bastion"
  display_name = "MileWise IAP Bastion Proxy"
  depends_on   = [google_project_service.enabled]
}

resource "google_cloud_run_v2_service_iam_member" "bastion_invoker" {
  count    = var.enable_internal_access ? 1 : 0
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.dashboard.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.bastion[0].email}"
}

resource "google_project_iam_member" "bastion_logging" {
  count   = var.enable_internal_access ? 1 : 0
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.bastion[0].email}"
}

resource "google_compute_instance" "bastion" {
  count                     = var.enable_internal_access ? 1 : 0
  project                   = var.project_id
  name                      = "milewise-bastion"
  machine_type              = "e2-micro"
  zone                      = var.bastion_zone
  tags                      = ["milewise-bastion"]
  allow_stopping_for_update = true

  boot_disk {
    initialize_params {
      image = "projects/debian-cloud/global/images/family/debian-12"
      size  = 10
      type  = "pd-standard"
    }
  }

  network_interface {
    subnetwork = google_compute_subnetwork.workload[0].id
  }

  service_account {
    email  = google_service_account.bastion[0].email
    scopes = ["https://www.googleapis.com/auth/cloud-platform"]
  }

  shielded_instance_config {
    enable_secure_boot          = true
    enable_vtpm                 = true
    enable_integrity_monitoring = true
  }

  metadata = {
    enable-oslogin         = "TRUE"
    block-project-ssh-keys = "TRUE"
    serial-port-enable     = "FALSE"
    startup-script         = local.bastion_startup_script
  }

  depends_on = [
    google_project_service.enabled,
    google_compute_forwarding_rule.dashboard,
    google_cloud_run_v2_service_iam_member.bastion_invoker,
  ]
}

resource "google_iap_tunnel_instance_iam_member" "bastion_users" {
  for_each   = var.enable_internal_access ? toset(var.iap_tunnel_members) : toset([])
  project    = var.project_id
  zone       = var.bastion_zone
  instance   = google_compute_instance.bastion[0].name
  role       = "roles/iap.tunnelResourceAccessor"
  member     = each.value
  depends_on = [google_project_service.enabled]
}
