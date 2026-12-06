"""Failover demo: clients keep working while the primary provider goes down.

Runs the gateway on a local port with three fake providers in one fallback
chain (primary -> secondary -> local), sends steady traffic with the official
OpenAI client (half streaming, half not) and changes the primary's behaviour
through the failure simulator along the way:

   0-5 s   healthy
   5-10 s  down: connection refused
  10-15 s  hangs: every call times out
  15-20 s  healthy again (the breaker's half-open probe brings it back)

    uv run python scripts/demo_failover.py [--out docs/failover-demo.md]
"""

from __future__ import annotations

import argparse
import socket
import statistics
import sys
import threading
import time
from collections import Counter, defaultdict

import httpx
import openai
import uvicorn

from relay.app import create_app
from relay.config import Settings

PHASES = [(0, "healthy", {"fail_mode": "none"}),
          (5, "down (connection refused)", {"fail_mode": "connection"}),
          (10, "hangs (timeouts)", {"fail_mode": "timeout"}),
          (15, "healthy again", {"fail_mode": "none"})]
DURATION = 20
WORKERS = 8

SETTINGS = {
    "reliability": {"max_attempts": 2, "base_delay_s": 0.05, "max_delay_s": 0.2,
                    "first_chunk_timeout_s": 1.0, "breaker_failure_threshold": 5, "breaker_reset_s": 2.0},
    "providers": {
        "primary": {"type": "fake", "timeout_s": 0.5, "options": {"latency_ms": 20, "reply": "svar fra primary"}},
        "secondary": {"type": "fake", "options": {"latency_ms": 35, "reply": "svar fra secondary"}},
        "local": {"type": "fake", "options": {"latency_ms": 60, "reply": "svar fra local"}},
    },
    "aliases": {"smart": {"targets": [{"provider": "primary", "model": "p"},
                                      {"provider": "secondary", "model": "s"},
                                      {"provider": "local", "model": "l"}]}},
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/failover-demo.md")
    args = ap.parse_args()

    app = create_app(Settings.model_validate(SETTINGS))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    base = f"http://127.0.0.1:{port}"

    results: list[tuple[float, bool, str, float]] = []  # (t, ok, provider, latency)
    lock = threading.Lock()
    start = time.monotonic()
    stop = start + DURATION

    def worker(i: int) -> None:
        client = openai.OpenAI(base_url=f"{base}/v1", api_key="demo", max_retries=0, timeout=10)
        n = 0
        while time.monotonic() < stop:
            n += 1
            t0 = time.monotonic()
            try:
                if (i + n) % 2:
                    raw = client.chat.completions.with_raw_response.create(
                        model="smart", messages=[{"role": "user", "content": "hej"}])
                    text = raw.parse().choices[0].message.content
                else:
                    raw = client.chat.completions.with_raw_response.create(
                        model="smart", messages=[{"role": "user", "content": "hej"}], stream=True)
                    text = "".join(c.choices[0].delta.content or "" for c in raw.parse() if c.choices)
                ok = text.startswith("svar fra")
                provider = raw.headers.get("x-relay-provider", "?")
            except Exception:  # noqa: BLE001 - every client-visible failure counts
                ok, provider = False, "error"
            with lock:
                results.append((t0 - start, ok, provider, time.monotonic() - t0))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(WORKERS)]
    for t in threads:
        t.start()
    admin = httpx.Client(base_url=base)
    for at, _label, opts in PHASES:
        time.sleep(max(0.0, start + at - time.monotonic()))
        admin.post("/admin/providers/primary/fake", json=opts)
    for t in threads:
        t.join()
    breaker = app.state.gateway.breakers["primary"]
    server.should_exit = True

    # -- report --------------------------------------------------------------
    by_second: dict[int, list] = defaultdict(list)
    for r in results:
        by_second[int(r[0])].append(r)
    phase_of = lambda sec: next(label for at, label, _ in reversed(PHASES) if sec >= at)  # noqa: E731
    total = len(results)
    failed = sum(1 for r in results if not r[1])
    lines = [
        "# Failover-demo",
        "",
        f"{WORKERS} klienter med den officielle OpenAI-klient i {DURATION} s, halvdelen med streaming. "
        "Aliaset `smart` = primary → secondary → local (alle falske udbydere). "
        "Primary tages ned via fejlsimulatoren undervejs.",
        "",
        f"**Forespørgsler: {total}, fejl set af klienterne: {failed} "
        f"({100 * (total - failed) / total:.2f} % succes).**",
        "",
        "| Sekund | Primary er | Forespørgsler | Fejl | primary | secondary | local | p50 latency (ms) | p99 latency (ms) |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sec in sorted(by_second):
        rows = by_second[sec]
        served = Counter(r[2] for r in rows)
        lat = sorted(r[3] * 1000 for r in rows)
        p99 = lat[min(len(lat) - 1, int(len(lat) * 0.99))]
        lines.append(
            f"| {sec} | {phase_of(sec)} | {len(rows)} | {sum(1 for r in rows if not r[1])} | "
            f"{served['primary']} | {served['secondary']} | {served['local']} | "
            f"{statistics.median(lat):.0f} | {p99:.0f} |")
    lines += ["", "Circuit breaker for primary (tid i sekunder fra start):", ""]
    wall0 = time.time() - (time.monotonic() - start)
    lines += [f"- {t - wall0:5.1f} s → `{state}`" for t, state in breaker.transitions]
    report = "\n".join(lines) + "\n"
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(report)
    sys.stdout.reconfigure(encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
