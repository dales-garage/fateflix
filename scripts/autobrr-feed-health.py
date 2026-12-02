#!/usr/bin/env python3
"""Expose the freshness of FateFlix's expected autobrr feeds on loopback."""

import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import math
from pathlib import Path
import time
from urllib.request import Request, urlopen


def feed_problems(metrics, intervals, now):
    last_runs = {}
    next_runs = {}
    starting = False
    for line in metrics.splitlines():
        if line.startswith("process_start_time_seconds "):
            started = float(line.split()[1])
            starting = 0 <= now - started < 120
        for metric, runs in (
            ("autobrr_feed_last_run_timestamp_seconds", last_runs),
            ("autobrr_feed_next_run_timestamp_seconds", next_runs),
        ):
            prefix = metric + "{feed="
            if line.startswith(prefix):
                label, value = line[len(prefix) :].rsplit("} ", 1)
                name = json.loads(label)
                if name in intervals:
                    timestamp = float(value)
                    if name in runs or not math.isfinite(timestamp) or timestamp <= 0:
                        raise ValueError("Invalid feed timestamp")
                    runs[name] = timestamp

    problems = []
    for name, minutes in intervals.items():
        last_run = last_runs.get(name)
        fresh = last_run is not None and 0 <= now - last_run <= (2 * minutes + 5) * 60
        # autobrr registers feed jobs in stages after startup. A recently
        # successful feed can briefly have no advertised next run.
        if name not in next_runs and not (starting and fresh):
            problems.append(f"{name}: no scheduled poll")
        elif last_run is None:
            problems.append(f"{name}: no successful poll")
        elif not fresh:
            problems.append(
                f"{name}: last successful poll outside its freshness window"
            )
    return problems


class FeedHealth(HTTPServer):
    def __init__(self, port, metrics_port, intervals):
        self.metrics_url = f"http://127.0.0.1:{metrics_port}/metrics"
        self.intervals = intervals
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def do_GET(self):
        if self.path != "/health":
            self.send_error(404)
            return

        try:
            req = Request(self.server.metrics_url, headers={"Accept": "text/plain"})
            with urlopen(req, timeout=5) as response:
                metrics = response.read(262145)
            if len(metrics) > 262144:
                raise ValueError("Metrics response too large")
            problems = feed_problems(
                metrics.decode(), self.server.intervals, time.time()
            )
        except (OSError, ValueError):
            problems = ["Autobrr feed metrics unavailable"]

        self.send_response(503 if problems else 200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(("\n".join(problems or ["fresh"]) + "\n").encode())

    def log_message(self, *_args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--port", type=int, default=9201)
    parser.add_argument("--metrics-port", type=int, default=9074)
    args = parser.parse_args()
    intervals = json.loads(args.config.read_text())
    if (
        not isinstance(intervals, dict)
        or not intervals
        or not all(type(i) is int and i > 0 for i in intervals.values())
    ):
        parser.error(
            "Expected a nonempty mapping of feed names to positive minute intervals"
        )
    with FeedHealth(args.port, args.metrics_port, intervals) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
