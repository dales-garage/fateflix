#!/usr/bin/env python3
"""Read-only live checks and secret-free deployment status for Comin/Notifiarr."""

import argparse
import bz2
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import time
import tomllib
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
import sys

# Also works when imported by the migration test loader.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nixflix_ops as ops
import nixflix_playback
import nixflix_retention

STATE = Path("/var/lib/nixflix-gitops")


def read_json(path):
    return json.loads(Path(path).read_text())


def write_json(name, value):
    STATE.mkdir(mode=0o700, exist_ok=True)
    target = STATE / name
    tmp = target.with_suffix(".tmp-" + str(os.getpid()))
    tmp.write_text(json.dumps(value, indent=2) + "\n")
    tmp.chmod(0o600)
    tmp.replace(target)


def http(url, headers=None, probe=False):
    try:
        with urlopen(Request(url, headers=headers or {}), timeout=10) as response:
            return response.status if probe else json.load(response)
    except HTTPError as error:
        if probe and error.code in (401, 403):
            return error.code
        raise


def active(unit):
    subprocess.run(["systemctl", "is-active", "--quiet", unit], check=True)


def arr(name, port, version, *, notifiarr_enabled=True):
    key = ET.parse(f"/var/lib/{name}/config.xml").findtext("ApiKey")
    base = f"http://127.0.0.1:{port}/api/{version}"
    headers = {"X-Api-Key": key}
    http(base + "/system/status", headers)
    if notifiarr_enabled:
        connections = http(base + "/notification", headers)
        if not any(c.get("implementation") == "Notifiarr" for c in connections):
            raise ValueError("Notifiarr connection missing")


def arr_names(manifest):
    return {
        name for name, spec in manifest["serviceCatalog"].items() if spec["apiVersion"]
    }


def service(name, port, spec, *, notifiarr_enabled=True):
    active(spec["unit"])
    http(f"http://127.0.0.1:{port}{spec['healthPath']}", probe=True)
    if spec["apiVersion"]:
        arr(name, port, spec["apiVersion"], notifiarr_enabled=notifiarr_enabled)


def tracearr_alert_relay():
    active("podman-tracearr-alerts")
    subprocess.run(
        [
            "podman",
            "exec",
            "tracearr-alerts",
            "node",
            "--input-type=module",
            "-e",
            "const result = await fetch('http://127.0.0.1:9099/health', "
            "{signal: AbortSignal.timeout(3000)}); "
            "process.exitCode = result.status === 204 ? 0 : 1;",
        ],
        check=True,
        timeout=8,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def nas():
    assert ops.nas_ready()


def warning_categories(warnings):
    counts = {}
    for warning in warnings:
        source = str(warning.get("source", "")).lower()
        # Never publish messages, URLs, titles or provider names from Arr.
        category = (
            "indexer"
            if "indexer" in source
            else (
                "removed-metadata"
                if any(x in source for x in ("removed", "metadata", "deleted"))
                else "download-client" if "downloadclient" in source else "other"
            )
        )
        counts[category] = counts.get(category, 0) + 1
    return {
        "status": "warning" if warnings else "ok",
        "counts": counts,
        "total": len(warnings),
    }


def arr_advisory(name, port, version):
    try:
        key = ET.parse(f"/var/lib/{name}/config.xml").findtext("ApiKey")
        return warning_categories(
            http(f"http://127.0.0.1:{port}/api/{version}/health", {"X-Api-Key": key})
        )
    except Exception as error:
        return {"status": "unknown", "error_type": type(error).__name__}


def credentials(notifiarr_enabled=True):
    paths = list(Path("/var/lib/nixflix-secrets/current").iterdir())
    if notifiarr_enabled:
        paths.append(Path("/var/lib/nixflix-secrets/notifiarr-api-key"))
    assert len(paths) > 1
    for path in paths:
        stat = path.stat()
        assert stat.st_uid == 0 and not stat.st_mode & 0o077


def completed_oneshot(name, wait_seconds=245):
    # A running oneshot has no exit timestamp yet. Wait read-only for its
    # bounded execution instead of publishing a false failure on each retry.
    deadline = time.monotonic() + wait_seconds
    while True:
        output = subprocess.check_output(
            [
                "systemctl",
                "show",
                name,
                "-p",
                "ActiveState",
                "-p",
                "Result",
                "-p",
                "ExecMainExitTimestampMonotonic",
            ],
            text=True,
            timeout=5,
        )
        state = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
        if state["ActiveState"] not in ("activating", "deactivating"):
            assert state["Result"] == "success"
            assert int(state["ExecMainExitTimestampMonotonic"]) > 0
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                "Reconciliation did not finish within its execution limit"
            )
        time.sleep(min(1, remaining))


def notifiarr():
    active("notifiarr")
    http("http://127.0.0.1:5454/", probe=True)
    data = Path("/run/notifiarr/notifiarr.conf").read_bytes()
    if data.startswith(b"BZh"):
        data = bz2.decompress(data)
    cfg = tomllib.loads(data.decode())
    for name in (
        "sonarr",
        "radarr",
        "lidarr",
        "prowlarr",
        "sabnzbd",
        "plex",
        "tautulli",
    ):
        assert cfg.get(name), name
    assert not cfg.get("readarr")
    completed_oneshot("notifiarr-connections")


def seerr(port):
    key = read_json("/var/lib/seerr/settings.json")["main"]["apiKey"]
    cfg = http(
        f"http://127.0.0.1:{port}/api/v1/settings/notifications/webhook",
        {"X-Api-Key": key},
    )
    assert cfg["enabled"] and cfg["options"]["webhookUrl"].startswith(
        "https://notifiarr.com/api/v1/notification/seerr/"
    )


def plex(port):
    token = (
        ET.parse("/var/lib/plex/Plex Media Server/Preferences.xml")
        .getroot()
        .get("PlexOnlineToken")
    )
    http(
        f"http://127.0.0.1:{port}/library/sections",
        {"X-Plex-Token": token, "Accept": "application/json"},
    )


def sabnzbd(port):
    key = Path("/var/lib/nixflix-secrets/current/sabnzbd").read_text().strip()
    value = http(
        f"http://127.0.0.1:{port}/api?"
        + urlencode({"mode": "queue", "output": "json", "apikey": key})
    )
    assert "queue" in value


def networking():
    assert Path("/etc/nixflix/mode").read_text().strip() == "production"
    active("sshd")
    active("xen-guest-agent")
    # Exercise the deployed reverse proxy and its host routing, not just open ports.
    key = ET.parse("/var/lib/sonarr/config.xml").findtext("ApiKey")
    status = http(
        "http://127.0.0.1/api/v3/system/status",
        {"Host": "sonarr.vm.internal", "X-Api-Key": key},
    )
    assert status.get("appName") == "Sonarr"


def run_check(item):
    name, check = item
    try:
        check()
        return name, {"healthy": True}
    except Exception as error:
        # Exception strings can contain credential-bearing URLs: never publish them.
        return name, {"healthy": False, "error_type": type(error).__name__}


def check():
    manifest = read_json("/etc/nixflix/gitops-services.json")
    services = manifest["services"]
    catalog = manifest["serviceCatalog"]
    if set(services) != set(catalog):
        raise ValueError("Service catalog and port manifest disagree")
    monitoring = manifest.get("monitoring", {})
    notifiarr_enabled = monitoring.get("notifiarr", True)
    jobs = [
        (
            name,
            lambda n=name, p=port: service(
                n, p, catalog[n], notifiarr_enabled=notifiarr_enabled
            ),
        )
        for name, port in services.items()
        if catalog[name]["aliasOf"] is None
    ]
    jobs += [
        ("nas", nas),
        ("credentials", lambda: credentials(notifiarr_enabled)),
        ("networking", networking),
        ("plex-api", lambda: plex(services["plex"])),
        ("comin", lambda: active("comin")),
    ]
    if notifiarr_enabled:
        jobs += [
            ("notifiarr", notifiarr),
            ("seerr-webhook", lambda: seerr(services["seerr"])),
        ]
        if monitoring.get("tracearrAlertRelay", False):
            jobs.append(("tracearr-alert-relay", tracearr_alert_relay))
    if "sabnzbd" in services:
        jobs.append(("sabnzbd-api", lambda: sabnzbd(services["sabnzbd"])))
    with ThreadPoolExecutor(max_workers=6) as executor:
        checks = dict(executor.map(run_check, jobs))
        advisories = dict(
            executor.map(
                lambda item: (item[0], arr_advisory(*item)),
                [
                    (name, port, catalog[name]["apiVersion"])
                    for name, port in services.items()
                    if name in arr_names(manifest)
                ],
            )
        )
    report = {
        "checked": time.time(),
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "system": os.path.realpath("/run/current-system"),
        "healthy": all(c["healthy"] for c in checks.values()),
        "checks": checks,
        "advisories": {"capacity": ops.cached_probe(), "applications": advisories},
    }
    write_json("health.json", report)
    print(json.dumps(report))
    return 0 if report["healthy"] else 1


def hook():
    phase, status = os.environ["COMIN_PHASE"], os.environ["COMIN_STATUS"]
    event = {
        "sha": os.environ["COMIN_GIT_SHA"],
        "phase": phase,
        "status": status,
        "checked": time.time(),
    }
    write_json(phase + ".json", event)
    if phase == "deploy" and status == "done":
        event["system"] = os.path.realpath("/run/current-system")
        write_json("deployed.json", event)
        subprocess.run(
            ["systemctl", "start", "--no-block", "nixflix-playback.service"],
            check=False,
            timeout=10,
        )


def check_until_ready(wait_seconds):
    deadline = time.monotonic() + wait_seconds
    while True:
        result = check()
        if result == 0 or time.monotonic() >= deadline:
            return result
        time.sleep(min(10, max(0, deadline - time.monotonic())))


PLATFORM_CHECKS = ("nas", "credentials", "networking", "comin")


def healthy(report, build, deploy, now, boot_id, system, *, platform=False, check=None):
    if not (
        0 <= now - report["checked"] < 900
        and report.get("boot_id") == boot_id
        and report.get("system") == system
    ):
        return False
    checks = report.get("checks", {})
    if check is not None:
        return checks.get(check, {}).get("healthy") is True
    if build.get("status") == "failed" or deploy.get("status") == "failed":
        return False
    if platform:
        return all(
            checks.get(name, {}).get("healthy") is True for name in PLATFORM_CHECKS
        )
    return report.get("healthy", False)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/advisory/"):
            name = self.path.removeprefix("/advisory/")
            try:
                if name in ("capacity-warning", "capacity-critical"):
                    ok = ops.capacity_advisory(name.removeprefix("capacity-"))
                elif name in arr_names(read_json("/etc/nixflix/gitops-services.json")):
                    report = read_json(STATE / "health.json")
                    ok = (
                        ops.fresh(report, 900)
                        and report.get("system")
                        == os.path.realpath("/run/current-system")
                        and report["advisories"]["applications"][name]["status"] == "ok"
                    )
                else:
                    self.send_error(404)
                    return
            except (OSError, ValueError, KeyError):
                ok = False
            self.send_response(200 if ok else 503)
            self.end_headers()
            self.wfile.write(b"clear\n" if ok else b"warning-or-unknown\n")
            return
        relay_health = self.path == "/health/tracearr-alert-relay"
        if self.path not in ("/health", "/health/platform") and not relay_health:
            self.send_error(404)
            return
        try:
            report = read_json(STATE / "health.json")
            events = [
                (
                    read_json(STATE / (p + ".json"))
                    if (STATE / (p + ".json")).exists()
                    else {}
                )
                for p in ("build", "deploy")
            ]
            ok = healthy(
                report,
                *events,
                time.time(),
                Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                os.path.realpath("/run/current-system"),
                platform=self.path == "/health/platform",
                check="tracearr-alert-relay" if relay_health else None,
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            ok = False
        self.send_response(200 if ok else 503)
        self.end_headers()
        self.wfile.write(b"healthy\n" if ok else b"unhealthy\n")

    def log_message(self, *_args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=["check", "hook", "serve", "hold", "release", "playback", "retention"],
    )
    parser.add_argument(
        "service",
        nargs="?",
        default="all",
        help="Configured systemd service name, or all",
    )
    parser.add_argument("--if-changed", action="store_true")
    parser.add_argument(
        "--wait", type=int, default=0, help="Seconds to allow services to become ready"
    )
    args = parser.parse_args()
    os.umask(0o077)
    if args.action == "hook":
        hook()
    elif args.action == "check":
        return check_until_ready(args.wait)
    elif args.action in ("hold", "release"):
        ops.maintenance(args.action, args.service)
    elif args.action == "playback":
        return nixflix_playback.playback(args.if_changed)
    elif args.action == "retention":
        with ops.lock("retention", blocking=False):
            nixflix_retention.retention(http)
    else:
        HTTPServer(("127.0.0.1", 9199), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        # Metadata APIs may use credential-bearing query strings.
        sys.exit(
            "nixflix-health failed (" + type(error).__name__ + "); values suppressed."
        )
