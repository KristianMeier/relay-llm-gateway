"""Usage report demo: three teams send traffic through the gateway; the
report shows spend per team and per model.

Fake providers stand in for Claude Sonnet 5.5 and Haiku 5.5 and are priced
at those models' list prices, so the amounts are realistic for the token
counts (the fake counts one token per word). Runs in-process with fakeredis
and a temporary SQLite file: no Docker, no real provider.

    uv run python scripts/demo_usage.py [--out docs/usage-report.md]
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import tempfile

import fakeredis
import httpx

from relay.app import create_app
from relay.config import Settings
from relay.db import Database

ANSWER = " ".join(["ord"] * 400)  # a 400-token answer

SETTINGS = {
    "auth": {"required": True, "default_rpm": 10_000, "default_tpm": 10_000_000},
    "usd_to_dkk": 6.5,
    "prices": {
        "sonnet/claude-sonnet-5-5": {"input_usd_per_mtok": 2.0, "output_usd_per_mtok": 10.0},
        "haiku/claude-haiku-5-5": {"input_usd_per_mtok": 0.10, "output_usd_per_mtok": 0.50},
    },
    "providers": {
        "sonnet": {"type": "fake", "options": {"reply": ANSWER}},
        "haiku": {"type": "fake", "options": {"reply": ANSWER}},
    },
    "aliases": {
        "smart": {"targets": [{"provider": "sonnet", "model": "claude-sonnet-5-5"}]},
        "fast": {"targets": [{"provider": "haiku", "model": "claude-haiku-5-5"}]},
    },
}

# (team, budget DKK, [(alias, calls)])
TEAMS = [
    ("analyse", 25.0, [("smart", 400), ("fast", 200)]),
    ("kundeservice", 4.0, [("fast", 300), ("smart", 200)]),  # runs out of budget
    ("web", 10.0, [("fast", 500), ("smart", 50)]),
]
PROMPT = " ".join(["kontekst"] * 1500)  # a 1500-token prompt


async def main(out: str) -> None:
    os.environ["RELAY_ADMIN_KEY"] = "demo-admin"
    admin = {"authorization": "Bearer demo-admin"}
    with tempfile.TemporaryDirectory() as tmp:
        db = Database("sqlite+aiosqlite:///" + os.path.join(tmp, "demo.db").replace("\\", "/"))
        app = create_app(Settings.model_validate(SETTINGS), redis=fakeredis.FakeAsyncRedis(), db=db)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://relay") as c:
                warnings = {}
                for team, budget, traffic in TEAMS:
                    t = (await c.post("/admin/teams", json={"name": team, "monthly_budget_dkk": budget},
                                      headers=admin)).json()
                    key = (await c.post(f"/admin/teams/{t['id']}/keys", json={"user": f"{team}-app"},
                                        headers=admin)).json()["key"]
                    auth = {"authorization": f"Bearer {key}"}
                    for alias, n in traffic:
                        for _ in range(n):
                            r = await c.post("/v1/chat/completions", headers=auth, json={
                                "model": alias, "messages": [{"role": "user", "content": PROMPT}]})
                            if "x-relay-budget-warning" in r.headers and team not in warnings:
                                warnings[team] = r.headers["x-relay-budget-warning"]
                report = (await c.get("/admin/usage?format=markdown", headers=admin)).text
        await db.close()
    report += "\n## Budgetadvarsler\n\n" + "\n".join(f"- **{t}:** {w}" for t, w in warnings.items()) + "\n"
    with open(out, "w", encoding="utf-8") as f:
        f.write(report)
    sys.stdout.reconfigure(encoding="utf-8")
    print(report)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/usage-report.md")
    asyncio.run(main(ap.parse_args().out))
