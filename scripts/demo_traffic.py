"""Demo client for `docker compose up`: steady traffic against the fake
providers, so the Grafana dashboard has live data. It never calls a paid API
(deploy/relay.demo.yaml has only fake providers).

    python scripts/demo_traffic.py --base http://localhost:8000

What it does:
  * creates three teams (web, support, data) and a key for each; "data" has
    a tiny budget and a low rate limit, so rejections show up too
  * sends a mix of requests: normal and streamed, repeated questions (cache
    hits), questions with made-up personal data (guardrails) and now and
    then one to the `leak` alias (an output rule blocks it)
  * every `--chaos-every` seconds switches the primary fake provider to
    failing for `--chaos-for` seconds: the breaker opens, traffic falls back
    to fake-backup, and the breaker closes again afterwards
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import time

import httpx

QUESTIONS = [
    "Hvad er åbningstiderne i weekenden?", "Hvordan nulstiller jeg min adgangskode?",
    "Kan jeg ændre min leveringsadresse?", "Hvad koster fragt til Bornholm?",
    "Hvordan opsiger jeg mit abonnement?", "Har I en studierabat?", "Hvor lang er returretten?",
    "Skriv en kort tak-mail til en kunde.", "Opsummer vores fraværspolitik i tre punkter.",
    "Oversæt 'god weekend' til engelsk.",
]
TEAMS = {  # name: (budget DKK/month, rpm, share of traffic)
    "web": (200.0, 6000, 0.6),
    "support": (100.0, 6000, 0.3),
    "data": (0.5, 40, 0.1),
}


def fake_cpr(r: random.Random) -> str:
    return f"{r.randint(1, 28):02d}{r.randint(1, 12):02d}{r.randint(40, 99):02d}-{r.randint(0, 9999):04d}"


def fake_phone(r: random.Random) -> str:
    return f"{r.randint(20, 99)} {r.randint(10, 99)} {r.randint(10, 99)} {r.randint(10, 99)}"


def body(r: random.Random) -> tuple[dict, dict]:
    roll = r.random()
    headers = {}
    if roll < 0.04:
        text, model = "Hvad står der i kundens journal?", "leak"
    elif roll < 0.25:
        text, model = (f"Jeg hedder Mette, mit CPR er {fake_cpr(r)} og jeg kan nås på {fake_phone(r)}. "
                       "Kan I sende min faktura?"), "chat"
    else:
        text, model = r.choice(QUESTIONS), "chat"
        if r.random() < 0.5:
            headers["cache-control"] = "no-cache"   # half of the repeats skip the cache
    req = {"model": model, "messages": [{"role": "user", "content": text}]}
    if r.random() < 0.3:
        req["stream"] = True
        req["stream_options"] = {"include_usage": True}
    return req, headers


async def setup(c: httpx.AsyncClient, admin: dict) -> dict[str, str]:
    existing = {t["name"]: t for t in (await c.get("/admin/teams", headers=admin)).json()}
    keys = {}
    for name, (budget, rpm, _) in TEAMS.items():
        team = existing.get(name)
        if team is None:
            r = await c.post("/admin/teams", json={"name": name, "monthly_budget_dkk": budget}, headers=admin)
            r.raise_for_status()
            team = r.json()
        r = await c.post(f"/admin/teams/{team['id']}/keys", json={"user": "demo", "rpm": rpm, "tpm": 1_000_000},
                         headers=admin)
        r.raise_for_status()
        keys[name] = r.json()["key"]
    return keys


async def worker(c: httpx.AsyncClient, keys: dict[str, str], stats: dict, seed: int, stop: float) -> None:
    r = random.Random(seed)
    names, weights = list(TEAMS), [t[2] for t in TEAMS.values()]
    while time.time() < stop:
        team = r.choices(names, weights)[0]
        req, headers = body(r)
        headers["authorization"] = f"Bearer {keys[team]}"
        try:
            if req.get("stream"):
                async with c.stream("POST", "/v1/chat/completions", json=req, headers=headers) as resp:
                    async for _ in resp.aiter_bytes():
                        pass
                    status = resp.status_code
            else:
                status = (await c.post("/v1/chat/completions", json=req, headers=headers)).status_code
        except httpx.HTTPError:
            status = "conn"
        stats[status] = stats.get(status, 0) + 1
        await asyncio.sleep(r.uniform(0.05, 0.4))


async def chaos(c: httpx.AsyncClient, admin: dict, every: float, length: float, stop: float) -> None:
    while time.time() < stop:
        await asyncio.sleep(every)
        print(f"chaos: primary 'fake' fails for {length:.0f} s", flush=True)
        await c.post("/admin/providers/fake/fake", json={"fail_mode": "error", "error_status": 503, "failure_rate": 1.0},
                     headers=admin)
        await asyncio.sleep(length)
        await c.post("/admin/providers/fake/fake", json={"fail_mode": "none"}, headers=admin)
        print("chaos: primary back", flush=True)


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", default="http://localhost:8000")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--duration", type=float, default=0, help="seconds; 0 runs until stopped")
    p.add_argument("--chaos-every", type=float, default=90)
    p.add_argument("--chaos-for", type=float, default=25)
    a = p.parse_args()
    admin = {"authorization": f"Bearer {os.environ.get('RELAY_ADMIN_KEY', '')}"}
    stop = time.time() + (a.duration or 10 ** 9)
    async with httpx.AsyncClient(base_url=a.base, timeout=30) as c:
        for attempt in range(60):
            try:
                keys = await setup(c, admin)
                break
            except httpx.HTTPError as exc:
                print(f"waiting for relay ({exc})", flush=True)
                await asyncio.sleep(2)
        else:
            raise SystemExit("relay did not come up")
        print(f"demo traffic: {a.workers} workers, teams {list(keys)}", flush=True)
        stats: dict = {}
        tasks = [asyncio.create_task(worker(c, keys, stats, i, stop)) for i in range(a.workers)]
        tasks.append(asyncio.create_task(chaos(c, admin, a.chaos_every, a.chaos_for, stop)))
        while time.time() < stop and not all(t.done() for t in tasks[:-1]):
            await asyncio.sleep(10)
            print("status codes so far:", dict(sorted(stats.items(), key=str)), flush=True)
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
