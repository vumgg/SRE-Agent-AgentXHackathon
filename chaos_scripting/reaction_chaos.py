#!/usr/bin/env python3
"""
Chaos runner for local Reaction Commerce stack.

Goal:
- Generate realistic storefront GraphQL traffic against /graphql on port 4000.
- Inject controlled chaos by restarting a target container at intervals.
- Persist evidence that HTTP 500 responses occurred.

This script uses only Python stdlib + Docker CLI.
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


STATUS_QUERY = """
query StorefrontStatus {
  ping
  primaryShop {
    _id
    name
    slug
  }
}
""".strip()

CATALOG_QUERY = """
query CatalogItems($shopIds: [ID]!, $first: ConnectionLimitInt) {
  catalogItems(shopIds: $shopIds, first: $first) {
    nodes {
      ... on CatalogItemProduct {
        product {
          title
          slug
          pricing {
            displayPrice
          }
        }
      }
    }
  }
}
""".strip()


class SharedState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stop = False
        self.shop_id: str | None = None
        self.chaos_until = 0.0
        self.request_counts: Counter[str] = Counter()
        self.error_counts: Counter[str] = Counter()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def post_graphql(url: str, query: str, variables: dict[str, Any] | None, timeout: float) -> tuple[int, dict[str, Any] | None, str | None]:
    payload: dict[str, Any] = {"query": query}
    if variables is not None:
        payload["variables"] = variables

    body = json.dumps(payload).encode("utf-8")
    req = Request(url=url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")

    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw else None
            return int(resp.status), data, None
    except HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        data = None
        try:
            data = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            data = None
        return int(e.code), data, raw[:300]
    except URLError as e:
        return 0, None, f"URLError: {e.reason}"
    except Exception as e:  # noqa: BLE001
        return 0, None, f"Exception: {e}"


def run_chaos_restart(target_container: str, state: SharedState, window_seconds: float) -> str:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            ["docker", "restart", target_container],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if proc.returncode == 0:
            with state.lock:
                state.chaos_until = max(state.chaos_until, time.monotonic() + window_seconds)
            return f"ok restart={target_container} took={time.monotonic() - started:.2f}s"
        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()
        return f"failed restart={target_container} rc={proc.returncode} out={stdout} err={stderr}"
    except Exception as e:  # noqa: BLE001
        return f"exception restart={target_container} err={e}"


def worker(worker_id: int, args: argparse.Namespace, state: SharedState, out_file: Path) -> None:
    rng = random.Random(args.seed + worker_id)
    gql_url = args.graphql_url

    while True:
        with state.lock:
            if state.stop:
                return
            shop_id = state.shop_id
            in_chaos = time.monotonic() < state.chaos_until

        if shop_id and rng.random() > 0.35:
            op = "CatalogItems"
            query = CATALOG_QUERY
            variables = {"shopIds": [shop_id], "first": rng.choice([6, 9, 12])}
        else:
            op = "StorefrontStatus"
            query = STATUS_QUERY
            variables = None

        started = time.monotonic()
        status, data, err_text = post_graphql(gql_url, query, variables, timeout=args.request_timeout)
        latency_ms = round((time.monotonic() - started) * 1000, 2)

        if status == 200 and data and not err_text:
            # Capture shop_id once from healthy status calls.
            maybe_shop_id = data.get("data", {}).get("primaryShop", {}).get("_id")
            if maybe_shop_id:
                with state.lock:
                    if not state.shop_id:
                        state.shop_id = str(maybe_shop_id)

        line = {
            "ts": now_iso(),
            "worker": worker_id,
            "phase": "chaos" if in_chaos else "steady",
            "op": op,
            "status": status,
            "latency_ms": latency_ms,
            "has_graphql_errors": bool(data and data.get("errors")),
            "error": err_text,
        }

        with state.lock:
            state.request_counts[str(status)] += 1
            if err_text:
                state.error_counts[err_text.split(":", 1)[0]] += 1

        with out_file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=True) + "\n")

        time.sleep(rng.uniform(args.sleep_min, args.sleep_max))


def chaos_loop(args: argparse.Namespace, state: SharedState, events_file: Path) -> None:
    if args.chaos_every <= 0:
        return

    start = time.monotonic()
    next_chaos = start + args.chaos_first_after

    while True:
        with state.lock:
            if state.stop:
                return

        now = time.monotonic()
        if now >= next_chaos:
            msg = run_chaos_restart(args.chaos_container, state, args.chaos_window)
            event = {
                "ts": now_iso(),
                "event": "container_restart",
                "container": args.chaos_container,
                "result": msg,
            }
            with events_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=True) + "\n")
            next_chaos = now + args.chaos_every

        time.sleep(0.2)


def collect_container_logs(container: str, since_seconds: int, target_file: Path) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["docker", "logs", container, "--since", f"{since_seconds}s"],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout or "docker logs failed").strip()

        target_file.write_text(proc.stdout or "", encoding="utf-8")
        return True, "ok"
    except Exception as e:  # noqa: BLE001
        return False, str(e)


def filter_500_lines(source: Path, target: Path) -> int:
    if not source.exists():
        target.write_text("", encoding="utf-8")
        return 0

    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    matches = [ln for ln in lines if "500" in ln]
    target.write_text("\n".join(matches) + ("\n" if matches else ""), encoding="utf-8")
    return len(matches)


def filter_request_500_events(source_jsonl: Path, target_log: Path) -> int:
    if not source_jsonl.exists():
        target_log.write_text("", encoding="utf-8")
        return 0

    matches: list[str] = []
    for line in source_jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if int(obj.get("status", 0)) == 500:
            matches.append(line)

    target_log.write_text("\n".join(matches) + ("\n" if matches else ""), encoding="utf-8")
    return len(matches)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate Reaction chaos traffic and collect 500 evidence.")
    parser.add_argument("--graphql-url", default="http://localhost:4000/graphql", help="Target GraphQL URL (storefront proxy recommended).")
    parser.add_argument("--duration", type=int, default=90, help="Total run duration in seconds.")
    parser.add_argument("--workers", type=int, default=5, help="Number of concurrent traffic workers.")
    parser.add_argument("--request-timeout", type=float, default=4.0, help="HTTP timeout per request in seconds.")
    parser.add_argument("--sleep-min", type=float, default=0.08, help="Minimum pause between worker requests.")
    parser.add_argument("--sleep-max", type=float, default=0.25, help="Maximum pause between worker requests.")
    parser.add_argument("--chaos-container", default="hackaton_x-api-1", help="Container to restart for fault injection.")
    parser.add_argument("--chaos-first-after", type=float, default=8.0, help="Seconds to wait before first chaos event.")
    parser.add_argument("--chaos-every", type=float, default=18.0, help="Seconds between chaos restarts. Set <=0 to disable.")
    parser.add_argument("--chaos-window", type=float, default=10.0, help="How long after restart requests are tagged as chaos phase.")
    parser.add_argument("--evidence-container", default="hackaton_x-storefront-1", help="Container whose logs are archived for evidence.")
    parser.add_argument("--output-dir", default="chaos_scripting/output", help="Directory where evidence files are written.")
    parser.add_argument("--seed", type=int, default=417, help="Random seed for reproducibility.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    out_dir = Path(args.output_dir) / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    requests_jsonl = out_dir / "requests.jsonl"
    events_jsonl = out_dir / "chaos_events.jsonl"
    summary_json = out_dir / "summary.json"

    state = SharedState()

    threads: list[threading.Thread] = []

    for i in range(args.workers):
        t = threading.Thread(target=worker, args=(i + 1, args, state, requests_jsonl), daemon=True)
        t.start()
        threads.append(t)

    chaos_thread = threading.Thread(target=chaos_loop, args=(args, state, events_jsonl), daemon=True)
    chaos_thread.start()

    started = time.monotonic()
    while time.monotonic() - started < args.duration:
        time.sleep(0.25)

    with state.lock:
        state.stop = True

    for t in threads:
        t.join(timeout=5)
    chaos_thread.join(timeout=5)

    run_seconds = round(time.monotonic() - started, 2)
    status_counts = dict(state.request_counts)

    # Collect container logs as additional evidence.
    logs_file = out_dir / "container_logs.txt"
    logs_ok, logs_msg = collect_container_logs(args.evidence_container, int(args.duration + 120), logs_file)

    logs_500_file = out_dir / "container_logs_500_only.txt"
    logs_500_lines = filter_500_lines(logs_file, logs_500_file) if logs_ok else 0

    request_500_file = out_dir / "request_500_only.log"
    request_500_lines = filter_request_500_events(requests_jsonl, request_500_file)

    summary = {
        "run_id": run_id,
        "timestamp_utc": now_iso(),
        "graphql_url": args.graphql_url,
        "chaos_container": args.chaos_container,
        "evidence_container": args.evidence_container,
        "duration_seconds": run_seconds,
        "workers": args.workers,
        "status_counts": status_counts,
        "http_500_count": int(state.request_counts.get("500", 0)),
        "transport_error_count": int(state.request_counts.get("0", 0)),
        "error_buckets": dict(state.error_counts),
        "requests_file": str(requests_jsonl),
        "events_file": str(events_jsonl),
        "logs_file": str(logs_file) if logs_ok else None,
        "logs_collection_status": logs_msg,
        "logs_500_lines": logs_500_lines,
        "logs_500_file": str(logs_500_file) if logs_ok else None,
        "request_500_lines": request_500_lines,
        "request_500_file": str(request_500_file),
    }

    summary_json.write_text(json.dumps(summary, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")

    print("=== Chaos run complete ===")
    print(f"run_id: {run_id}")
    print(f"output: {out_dir}")
    print(f"status_counts: {status_counts}")
    print(f"http_500_count: {summary['http_500_count']}")
    print(f"logs_500_lines: {logs_500_lines}")
    print(f"request_500_lines: {request_500_lines}")

    if summary["http_500_count"] == 0:
        print("WARNING: No HTTP 500 responses observed in request trace.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
