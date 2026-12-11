"""Load and chaos tests against the fake HTTP provider only.

    uv run python scripts/loadtest.py up         # build and start the stack
    uv run python scripts/loadtest.py overhead   # gateway vs. calling the provider directly
    uv run python scripts/loadtest.py capacity   # raise the rate until the gateway can't keep up
    uv run python scripts/loadtest.py chaos      # kill, then freeze, the primary under load
    uv run python scripts/loadtest.py report     # docs/load-test.md and the graphs
    uv run python scripts/loadtest.py down

k6 sends an open-model load (a fixed number of new requests per second), so
a slow gateway can't hide by slowing the clients down. Chaos timestamps come
from Docker's event log, which shares its clock with k6.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl

import httpx
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "deploy" / "loadtest"
RESULTS = HERE / "results"
SUMMARY = ROOT / "docs" / "load-test.json"
GATEWAY, ADMIN = "http://127.0.0.1:8100", {"authorization": "Bearer loadtest-admin"}
UPSTREAM_MS = 200
COMPOSE = ["docker", "compose", "-f", str(HERE / "docker-compose.yml")]


def compose(*args: str, check: bool = True) -> str:
    r = subprocess.run([*COMPOSE, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise SystemExit(f"docker compose {' '.join(args)} failed:\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    return r.stdout


def save(section: str, data) -> None:
    all_ = json.loads(SUMMARY.read_text(encoding="utf-8")) if SUMMARY.exists() else {}
    all_[section] = data
    SUMMARY.write_text(json.dumps(all_, indent=1) + "\n", encoding="utf-8")


def new_key() -> str:
    """A team and key whose limits never get in the way; the checks still run."""
    with httpx.Client(base_url=GATEWAY, headers=ADMIN, timeout=20) as c:
        team = c.post("/admin/teams", json={"name": f"load-{time.time():.0f}", "monthly_budget_dkk": 1e9}).json()
        return c.post(f"/admin/teams/{team['id']}/keys",
                      json={"user": "k6", "rpm": 10_000_000, "tpm": 2_000_000_000}).json()["key"]


def k6(run: str, *, base: str, key: str, rate: int, seconds: int, stream_share: float = 0.0) -> list[dict]:
    """Run k6 and return one row per request: start, end, ms, ttfb and tags."""
    RESULTS.mkdir(exist_ok=True)
    env = {"RUN": run, "BASE": base, "KEY": key, "RATE": rate, "DURATION": f"{seconds}s",
           "STREAM_SHARE": stream_share}
    args = [x for k, v in env.items() for x in ("-e", f"{k}={v}")]
    compose("run", "--rm", "--no-deps", "k6", "run", "--quiet", *args, "--out", f"csv=/results/{run}.csv",
            "--summary-export", f"/results/{run}.json", "/k6.js")
    total, first = [], []
    with open(RESULTS / f"{run}.csv", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row["metric_name"] not in ("relay_req", "relay_ttfb"):
                continue
            value, end = float(row["metric_value"]), float(row["timestamp"]) / 1000
            if row["metric_name"] == "relay_req":
                total.append({"end": end, "start": end - value / 1000, "ms": value, **dict(parse_qsl(row["extra_tags"]))})
            else:
                first.append(value)
    for t, v in zip(total, first, strict=True):
        t["ttfb"] = v
    return total


def pct(rows: list[dict], q: float, field: str = "ms") -> float:
    return round(float(np.percentile([r[field] for r in rows], q)), 1) if rows else float("nan")


def stats(rows: list[dict], field: str = "ms") -> dict:
    return {"n": len(rows), "p50": pct(rows, 50, field), "p95": pct(rows, 95, field), "p99": pct(rows, 99, field),
            "errors": sum(r["outcome"] != "ok" for r in rows)}


def overhead() -> None:
    key = new_key()
    k6("warmup", base="http://relay:8000", key=key, rate=30, seconds=10)
    out = {"rate": 50, "seconds": 60, "upstream_ms": UPSTREAM_MS}
    for name, base in (("direct", "http://upstream-a:9000"), ("gateway", "http://relay:8000")):
        out[name] = stats(k6(f"overhead-{name}", base=base, key=key, rate=50, seconds=60))
        rows = k6(f"overhead-stream-{name}", base=base, key=key, rate=50, seconds=60, stream_share=1.0)
        out[f"{name}_ttft"] = stats(rows, "ttfb")
        print(name, out[name], "ttft", out[f"{name}_ttft"], flush=True)
    save("overhead", out)


def capacity() -> None:
    """Three rounds over the rates. A round holds a rate if >= 99 % of the
    planned requests finish, none fail, and p99 stays under the provider's
    latency + 250 ms. Capacity is the highest rate held in at least two
    rounds, with every lower rate held too."""
    key = new_key()
    k6("warmup", base="http://relay:8000", key=key, rate=50, seconds=10)
    rates = (50, 100, 125, 150, 175, 200, 225, 250, 300)
    rounds: dict[int, list[dict]] = {r: [] for r in rates}
    for n in range(3):
        for rate in rates:
            rows = k6(f"capacity-{rate}-{n}", base="http://relay:8000", key=key, rate=rate, seconds=20)
            begin = min(r["start"] for r in rows)
            ok = [r for r in rows if r["outcome"] == "ok"]
            s = {"completed_rps": round(sum(r["end"] <= begin + 21 for r in ok) / 20, 1), **stats(rows)}
            s["held"] = len(ok) >= 0.99 * rate * 20 and s["errors"] == 0 and s["p99"] < UPSTREAM_MS + 250
            rounds[rate].append(s)
            print(n, rate, s, flush=True)
            time.sleep(3)
    steps = []
    for rate, rs in rounds.items():
        med = {k: round(float(np.median([r[k] for r in rs])), 1) for k in ("completed_rps", "p50", "p95", "p99")}
        steps.append({"rate": rate, **med, "errors": sum(r["errors"] for r in rs),
                      "held": sum(r["held"] for r in rs), "rounds": rs})
    best = 0
    for s in steps:
        if s["held"] < 2:
            break
        best = s["rate"]
    direct = stats(k6("capacity-direct", base="http://upstream-a:9000", key=key, rate=rates[-1], seconds=20))
    print("max sustained:", best, "direct at", rates[-1], direct, flush=True)
    save("capacity", {"max_rps": best, "steps": steps, "direct": {"rate": rates[-1], **direct}})


QUIET_P95_MS = UPSTREAM_MS + 100


def chaos() -> None:
    """Wait for a quiet machine, then run. A run counts only if p95 in the
    seconds BEFORE the first fault was normal: otherwise the numbers describe
    whatever else the machine was doing. What happens after the fault is
    never a reason to discard a run."""
    key = new_key()
    discarded = 0
    while True:
        for _ in range(60):
            rows = k6("quiet", base="http://relay:8000", key=key, rate=50, seconds=10)
            if pct(rows, 95) < QUIET_P95_MS:
                break
            print("machine is busy, p95 =", pct(rows, 95), flush=True)
            time.sleep(45)
        else:
            raise SystemExit("gave up waiting for a quiet machine")
        if chaos_run(key, discarded):
            return
        discarded += 1


def chaos_run(key: str, discarded: int) -> bool:
    """t=20 kill, t=40 start again, t=60 freeze (docker pause), t=80 unfreeze."""
    best = json.loads(SUMMARY.read_text(encoding="utf-8"))["capacity"]["max_rps"]
    rate = max(10, best // 2)
    container = compose("ps", "-q", "upstream-a").strip()
    # Follow the events live: the daemon only remembers the last 256, and
    # health checks push ours out within a minute or two.
    follow = subprocess.Popen(["docker", "events", "--filter", f"container={container}",
                               "--format", "{{.TimeNano}} {{.Action}}"], stdout=subprocess.PIPE, text=True)
    plan = [(20, ["docker", "kill", container]), (40, ["docker", "start", container]),
            (60, ["docker", "pause", container]), (80, ["docker", "unpause", container])]

    def break_things():
        t0 = time.time() + 2   # k6 needs about this long to start
        for at, cmd in plan:
            time.sleep(max(0, t0 + at - time.time()))
            subprocess.run(cmd, capture_output=True, check=True)
            print("chaos:", cmd[1], flush=True)

    th = threading.Thread(target=break_things)
    th.start()
    rows = k6("chaos", base="http://relay:8000", key=key, rate=rate, seconds=100, stream_share=0.3)
    th.join()
    time.sleep(1)
    follow.terminate()
    log = follow.communicate()[0]
    events = {}
    for line in log.splitlines():
        ns, action = line.split(" ", 1)
        if action in ("die", "start", "pause", "unpause"):
            events[action] = int(ns) / 1e9
    before = [r for r in rows if r["end"] < events["die"]]
    if pct(before, 95) >= QUIET_P95_MS:
        print("discarded: p95 before the fault was", pct(before, 95), flush=True)
        return False
    analyse(rows, events, rate, discarded)
    return True


def analyse(rows: list[dict], events: dict, rate: int, discarded: int) -> None:
    begin = min(r["start"] for r in rows)
    out = {"rate": rate, "stream_share": 0.3, "discarded_runs": discarded,
           "before": stats([r for r in rows if r["end"] < events["die"]]), "total": len(rows), "events": {k: round(v - begin, 2) for k, v in events.items()}}
    outcomes: dict[str, int] = {}
    for r in rows:
        outcomes[f"{r['kind']}:{r['outcome']}"] = outcomes.get(f"{r['kind']}:{r['outcome']}", 0) + 1
    out["outcomes"] = outcomes
    for name, a, b in (("down", "die", "start"), ("frozen", "pause", "unpause")):
        t0, t1 = events[a], events[b]
        hit = [r for r in rows if r["end"] >= t0 and r["start"] <= t1]
        backup = sorted(r["end"] for r in hit if r["provider"] == "backup" and r["outcome"] == "ok")
        # Requests that had to wait for the primary to fail before falling back:
        # `attempts` counts failed tries too; with the breaker open it is 2 (skipped + ok).
        slow = [r for r in hit if int(r["attempts"]) > 2]
        bad = [r for r in hit if r["outcome"] != "ok"]
        out[name] = {
            "requests": len(hit), "errors": len(bad), "error_rate": round(len(bad) / len(hit), 5),
            "errors_json": sum(r["kind"] == "json" for r in bad), "errors_stream": sum(r["kind"] == "stream" for r in bad),
            "first_backup_answer_s": round(backup[0] - t0, 2) if backup else None,
            "max_ms": max(r["ms"] for r in hit), "p50": pct(hit, 50), "p99": pct(hit, 99),
            "waited_for_primary": len(slow),
            "last_waiter_started_s": round(max((r["start"] for r in slow), default=t0) - t0, 2),
        }
    out["error_rate"] = round(sum(r["outcome"] != "ok" for r in rows) / len(rows), 5)
    seconds = []
    for s in range(int(max(r["start"] for r in rows) - begin) + 1):
        part = [r for r in rows if s <= r["start"] - begin < s + 1]
        seconds.append({"t": s, "primary": sum(r["provider"] == "primary" and r["outcome"] == "ok" for r in part),
                        "backup": sum(r["provider"] == "backup" and r["outcome"] == "ok" for r in part),
                        "errors": sum(r["outcome"] != "ok" for r in part), "p50": pct(part, 50), "max": max((r["ms"] for r in part), default=0)})
    out["per_second"] = seconds
    save("chaos", out)
    print(json.dumps({k: v for k, v in out.items() if k != "per_second"}, indent=1))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "up":
        compose("build", "relay")
        compose("up", "-d", "--wait", "relay", "upstream-a", "upstream-b")
    elif cmd == "down":
        compose("--profile", "tools", "down", "-v")
    elif cmd == "report":
        sys.path.insert(0, str(ROOT))
        from scripts.loadtest_report import main as report
        report()
    elif cmd in ("overhead", "capacity", "chaos"):
        globals()[cmd]()
    else:
        raise SystemExit(__doc__)
