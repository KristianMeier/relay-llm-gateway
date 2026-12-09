"""Evaluate smart routing on 200 mixed Danish requests (evals/routing/eval.tsv).

Strategies compared: always big (Sonnet 5.5), always small (Haiku 5.5),
auto with the LLM classifier (Haiku judges EASY/HARD), auto with the local
classifier, and routing by the hand labels (an upper bound for a classifier).

Quality: Opus 5.5 compares the small model's answer with the big model's
answer (shown in random order as X and Y) and says which is better and by how
much. Score for the small answer: 1 if as good or better, 0.5 if slightly
worse, 0 if clearly worse. The big model's answer is the reference, so
"always big" scores 1 by definition; an auto strategy scores 1 on requests it
sends to the big model and the judge's score on the rest. Each request's
answer is generated once per model and reused by every strategy (the
strategies differ only in which answer they pick), so the comparison is
paired and cheap.

Every call goes through the gateway in-process (the real Anthropic adapter,
retries, pricing), with caches off.

Stages:
    uv run python evals/routing/run.py estimate          # free: token counting
    uv run python evals/routing/run.py run --yes --max-usd 8   # paid, resumable
    uv run python evals/routing/run.py report            # tables + CIs -> docs/routing-eval.md

Results are saved per call in evals/routing/results/*.jsonl; re-running `run`
skips what is already there.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import random
import re
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

import fakeredis  # noqa: E402
import httpx  # noqa: E402

from relay.config import Settings, SmartRoutingConfig  # noqa: E402
from relay.gateway import Gateway  # noqa: E402
from relay.observability.cost import Pricing  # noqa: E402
from relay.routing.smart_router import LLM_SYSTEM, LocalModel, SmartRouter  # noqa: E402

HERE = Path(__file__).parent
RESULTS = HERE / "results"
BIG, SMALL, JUDGE = "claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"
ANSWER_MAX_TOKENS = 1500
JUDGE_MAX_TOKENS = 250
CONCURRENCY = 4
BOOT = 5000

JUDGE_SYSTEM = """You are a strict evaluator of answers to Danish user requests.
Compare answer X and answer Y to the request on correctness, completeness and
how helpful they are for the user. Length is not quality: a short, correct
answer to a simple question is as good as a long one. A factual or
calculation error matters more than style.

Reply with only a JSON object:
{"better": "X" | "Y" | "same", "gap": "none" | "small" | "large", "reason": "<one short sentence>"}
"same" means equally good (gap "none"). "small" means a careful reader would
prefer the better one but the other is still fine. "large" means the worse
answer is wrong, incomplete or clearly less useful."""


def judge_user(prompt: str, x: str, y: str) -> str:
    return f"<request>\n{prompt}\n</request>\n\n<answer_X>\n{x}\n</answer_X>\n\n<answer_Y>\n{y}\n</answer_Y>"


def load_eval() -> list[dict]:
    with open(HERE / "eval.tsv", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    return [{"i": i, **r} for i, r in enumerate(rows)]


def settings() -> Settings:
    s = Settings.load(ROOT / "relay.yaml")
    s.cache.exact_enabled = False
    s.reliability.max_attempts = 4
    s.reliability.base_delay_s = 2.0
    s.reliability.max_delay_s = 20.0
    s.smart_routing = SmartRoutingConfig(easy=f"anthropic/{SMALL}", hard=f"anthropic/{BIG}",
                                         llm_alias=f"anthropic/{SMALL}")
    return s


def usd(s: Settings, model: str, usage: dict) -> float:
    p = s.prices[model]
    return (usage.get("prompt_tokens", 0) * p.input_usd_per_mtok
            + usage.get("completion_tokens", 0) * p.output_usd_per_mtok) / 1e6


# -- estimate (free) -------------------------------------------------------------


async def count_tokens(client: httpx.AsyncClient, model: str, system: str | None, user: str) -> int:
    body = {"model": model, "messages": [{"role": "user", "content": user}]}
    if system:
        body["system"] = system
    for attempt in range(6):
        r = await client.post("/v1/messages/count_tokens", json=body)
        if r.status_code == 429:
            await asyncio.sleep(float(r.headers.get("retry-after", 2 ** attempt)))
            continue
        r.raise_for_status()
        return r.json()["input_tokens"]
    raise RuntimeError("count_tokens kept failing")


async def estimate() -> None:
    s = settings()
    rows = load_eval()
    key = os.environ["ANTHROPIC_API_KEY"]
    headers = {"x-api-key": key, "anthropic-version": "2026-10-21"}
    sem = asyncio.Semaphore(CONCURRENCY)
    async with httpx.AsyncClient(base_url="https://api.anthropic.com", headers=headers, timeout=60) as c:
        async def one(r):
            async with sem:
                return (await count_tokens(c, BIG, None, r["prompt"]),
                        await count_tokens(c, SMALL, None, r["prompt"]),
                        await count_tokens(c, SMALL, LLM_SYSTEM, f"<request>\n{r['prompt']}\n</request>\nEASY or HARD?"),
                        await count_tokens(c, JUDGE, JUDGE_SYSTEM, judge_user(r["prompt"], "", "")))
        counts = await asyncio.gather(*(one(r) for r in rows))
    big_in, small_in, cls_in, judge_base = (np.array(x) for x in zip(*counts))
    n = len(rows)
    hard = np.array([r["label"] == "hard" for r in rows])

    def price(model, i, o):
        p = s.prices[model]
        return (i * p.input_usd_per_mtok + o * p.output_usd_per_mtok) / 1e6

    # Expected output lengths (tokens): an assumption, shown in the table.
    exp_out = {"big": np.where(hard, 900, 200), "small": np.where(hard, 750, 150)}
    lines = []

    def row(name, model, inp, out_expected, out_max):
        e, m = price(model, inp.sum(), out_expected.sum()), price(model, inp.sum(), out_max)
        lines.append((name, model, int(inp.sum()), int(out_expected.sum()), int(out_max), e, m))
        return e, m

    totals = [
        row("Svar, stor model", BIG, big_in, exp_out["big"], n * ANSWER_MAX_TOKENS),
        row("Svar, lille model", SMALL, small_in, exp_out["small"], n * ANSWER_MAX_TOKENS),
        row("LLM-klassifikator", SMALL, cls_in, np.full(n, 2), n * 3),
        row("Dommer (input = basis + to svar)", JUDGE,
            judge_base + exp_out["big"] + exp_out["small"], np.full(n, 80), n * JUDGE_MAX_TOKENS),
    ]
    judge_max_in = judge_base.sum() + 2 * n * ANSWER_MAX_TOKENS
    judge_ceiling = price(JUDGE, judge_max_in, n * JUDGE_MAX_TOKENS)
    exp_total = sum(t[0] for t in totals)
    ceiling = sum(t[1] for t in totals[:3]) + judge_ceiling

    out = ["| del | model | input-tokens (talt) | output-tokens (forventet) | output-loft | forventet USD | loft USD |",
           "|---|---|---:|---:|---:|---:|---:|"]
    for name, model, i, o, om, e, m in lines:
        if name.startswith("Dommer"):
            m = judge_ceiling
        out.append(f"| {name} | {model} | {i:,} | {o:,} | {om:,} | {e:.2f} | {m:.2f} |")
    out.append(f"| **I alt** | | | | | **{exp_total:.2f}** | **{ceiling:.2f}** |")
    md = "\n".join(out)
    md += (f"\n\n{n} forespørgsler ({hard.sum()} svære, {n - hard.sum()} lette). Input-tokens er talt med Anthropics "
           f"gratis count_tokens-endpoint. Forventet output antager 900/200 tokens (stor model, svær/let) og "
           f"750/150 (lille model). Loftet er max_tokens ({ANSWER_MAX_TOKENS} pr. svar, {JUDGE_MAX_TOKENS} pr. dom), "
           f"hvor dommerens input også regnes med to svar af fuld længde. Priser fra relay.yaml.")
    (RESULTS).mkdir(exist_ok=True)
    (RESULTS / "estimate.md").write_text(md, encoding="utf-8")
    print(md)


# -- run (paid) ------------------------------------------------------------------


class Ledger:
    def __init__(self, s: Settings, max_usd: float):
        self.s, self.max_usd, self.spent = s, max_usd, 0.0
        for f in RESULTS.glob("*.jsonl"):
            for line in f.read_text(encoding="utf-8").splitlines():
                self.spent += json.loads(line).get("usd", 0.0)

    def add(self, x: float) -> None:
        self.spent += x
        if self.spent > self.max_usd:
            raise SystemExit(f"stopped: spent {self.spent:.2f} USD > --max-usd {self.max_usd}")


def done(name: str) -> dict[int, dict]:
    f = RESULTS / f"{name}.jsonl"
    if not f.exists():
        return {}
    return {(r := json.loads(line))["i"]: r for line in f.read_text(encoding="utf-8").splitlines()}


def append(name: str, rec: dict) -> None:
    with open(RESULTS / f"{name}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


async def run(max_usd: float) -> None:
    s = settings()
    RESULTS.mkdir(exist_ok=True)
    gw = Gateway(s)
    router = SmartRouter(s.smart_routing, gw)
    ledger = Ledger(s, max_usd)
    rows = load_eval()
    sem = asyncio.Semaphore(CONCURRENCY)
    print(f"already spent: {ledger.spent:.4f} USD; cap {max_usd} USD")

    async def answer(name: str, model: str, r: dict):
        async with sem:
            t0 = time.perf_counter()
            result, target, attempts = await gw.chat({
                "model": f"anthropic/{model}", "max_tokens": ANSWER_MAX_TOKENS,
                "messages": [{"role": "user", "content": r["prompt"]}]})
            ms = (time.perf_counter() - t0) * 1000
        choice = result["choices"][0]
        cost = usd(s, model, result["usage"])
        append(name, {"i": r["i"], "text": choice["message"].get("content") or "", "finish": choice["finish_reason"],
                      "usage": result["usage"], "usd": cost, "ms": ms, "served_by": target.model,
                      "attempts": len(attempts)})
        ledger.add(cost)

    async def classify(r: dict):
        async with sem:
            d = await router.classify({"messages": [{"role": "user", "content": r["prompt"]}]}, method="llm")
        cost = usd(s, SMALL, d.usage) if d.usage else 0.0
        append("cls_llm", {"i": r["i"], "label": d.label, "source": d.source, "ms": d.latency_ms,
                           "usage": d.usage, "usd": cost})
        ledger.add(cost)

    async def judge(r: dict, big: dict, small: dict):
        small_is_x = random.Random(r["i"]).random() < 0.5
        x, y = (small["text"], big["text"]) if small_is_x else (big["text"], small["text"])
        async with sem:
            result, _, _ = await gw.chat({
                "model": f"anthropic/{JUDGE}", "max_tokens": JUDGE_MAX_TOKENS,
                "messages": [{"role": "system", "content": JUDGE_SYSTEM},
                             {"role": "user", "content": judge_user(r["prompt"], x, y)}]})
        text = result["choices"][0]["message"].get("content") or ""
        m = re.search(r"\{.*\}", text, re.S)
        verdict = json.loads(m.group(0)) if m else {}
        better, gap = verdict.get("better"), verdict.get("gap")
        small_label = "X" if small_is_x else "Y"
        if better in ("same", small_label) or gap == "none":
            score = 1.0
        elif gap == "small":
            score = 0.5
        elif gap == "large":
            score = 0.0
        else:
            score = None  # unparseable: reported, left out of the mean
        cost = usd(s, JUDGE, result["usage"])
        append("judge", {"i": r["i"], "small_is_x": small_is_x, "verdict": verdict, "raw": text[:500],
                         "score": score, "usage": result["usage"], "usd": cost})
        ledger.add(cost)

    try:
        for name, model in (("big", BIG), ("small", SMALL)):
            have = done(name)
            todo = [r for r in rows if r["i"] not in have]
            print(f"{name}: {len(todo)} to go")
            await asyncio.gather(*(answer(name, model, r) for r in todo))
        have = done("cls_llm")
        await asyncio.gather(*(classify(r) for r in rows if r["i"] not in have))
        big, small, have = done("big"), done("small"), done("judge")
        todo = [r for r in rows if r["i"] not in have]
        print(f"judge: {len(todo)} to go")
        await asyncio.gather(*(judge(r, big[r["i"]], small[r["i"]]) for r in todo))
    finally:
        await gw.aclose()
    print(f"done. total spent {ledger.spent:.4f} USD")


# -- report ---------------------------------------------------------------------


async def local_labels(rows) -> tuple[list[str], list[float]]:
    from relay.cache.embeddings import FastEmbedder

    s = settings()
    model = LocalModel.load(ROOT / "relay/routing/easy_hard.json")
    router = SmartRouter(s.smart_routing, Gateway(s),
                         FastEmbedder.shared(model.embedding_model, os.environ.get("FASTEMBED_CACHE_PATH")), model)
    await router.classify({"messages": [{"role": "user", "content": "opvarmning"}]}, method="local")
    labels, ms = [], []
    for r in rows:
        d = await router.classify({"messages": [{"role": "user", "content": r["prompt"]}]}, method="local")
        labels.append(d.label)
        ms.append(d.latency_ms)
    return labels, ms


def boot_ci(values: np.ndarray, stat=np.mean, seed: int = 0) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(values), (BOOT, len(values)))
    stats = np.array([stat(values[i]) for i in idx])
    return float(np.percentile(stats, 2.5)), float(np.percentile(stats, 97.5))


async def report(out: str) -> None:
    s = settings()
    rows = load_eval()
    n = len(rows)
    big, small, judge, cls = done("big"), done("small"), done("judge"), done("cls_llm")
    missing = [k for k, d in (("big", big), ("small", small), ("judge", judge), ("cls_llm", cls)) if len(d) < n]
    if missing:
        raise SystemExit(f"incomplete results: {missing}; run `run` first")
    loc_labels, loc_ms = await local_labels(rows)

    hard_hand = np.array([r["label"] == "hard" for r in rows])
    score_small = np.array([judge[i]["score"] if judge[i]["score"] is not None else np.nan for i in range(n)])
    unparsed = int(np.isnan(score_small).sum())
    score_small = np.nan_to_num(score_small, nan=0.5)  # unparseable verdicts count as "slightly worse"
    cost_big = np.array([big[i]["usd"] for i in range(n)])
    cost_small = np.array([small[i]["usd"] for i in range(n)])
    ms_big = np.array([big[i]["ms"] for i in range(n)])
    ms_small = np.array([small[i]["ms"] for i in range(n)])
    cls_cost = np.array([cls[i]["usd"] for i in range(n)])
    cls_ms = np.array([cls[i]["ms"] for i in range(n)])
    hard_llm = np.array([cls[i]["label"] == "hard" for i in range(n)])
    hard_loc = np.array([lab == "hard" for lab in loc_labels])

    strategies = {
        "Altid stor (Sonnet 5.5)": (np.ones(n, bool), 0, 0),
        "Altid lille (Haiku 5.5)": (np.zeros(n, bool), 0, 0),
        "auto, LLM-klassifikator": (hard_llm, cls_cost, cls_ms),
        "auto, lokal klassifikator": (hard_loc, 0, np.array(loc_ms)),
        "Håndmærker (loft for en klassifikator)": (hard_hand, 0, 0),
    }
    base_cost = cost_big.sum()
    table = ["| strategi | andel til stor model | kvalitet vs. stor model | klart dårligere svar | pris pr. 1.000 forespørgsler | besparelse | latenstid, middel | latenstid p95 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, (to_big, extra_cost, extra_ms) in strategies.items():
        q = np.where(to_big, 1.0, score_small)
        bad = np.where(to_big, 0.0, (score_small == 0).astype(float))
        cost = np.where(to_big, cost_big, cost_small) + extra_cost
        ms = np.where(to_big, ms_big, ms_small) + extra_ms
        q_lo, q_hi = boot_ci(q)
        b_lo, b_hi = boot_ci(bad)
        idx = np.random.default_rng(1).integers(0, n, (BOOT, n))
        saving = 1 - cost[idx].sum(1) / cost_big[idx].sum(1)
        s_lo, s_hi = np.percentile(saving, [2.5, 97.5])
        m_lo, m_hi = boot_ci(ms)
        per1000_usd = cost.mean() * 1000
        table.append(
            f"| {name} | {to_big.mean():.0%} | {q.mean():.1%} ({q_lo:.1%}–{q_hi:.1%}) | {bad.mean():.1%} ({b_lo:.1%}–{b_hi:.1%}) | "
            f"{per1000_usd:.2f} USD / {per1000_usd * s.usd_to_dkk:.0f} kr. | "
            f"{1 - cost.sum() / base_cost:.0%} ({s_lo:.0%}–{s_hi:.0%}) | {ms.mean() / 1000:.1f} s ({m_lo / 1000:.1f}–{m_hi / 1000:.1f}) | "
            f"{np.percentile(ms, 95) / 1000:.1f} s |")

    def agree(pred):
        tp = int((pred & hard_hand).sum())
        return (f"enighed {np.mean(pred == hard_hand):.0%}, svære fanget {tp / hard_hand.sum():.0%}, "
                f"lette sendt til stor {int((pred & ~hard_hand).sum())}")

    by_cat = {}
    for r in rows:
        by_cat.setdefault((r["label"], r["category"]), []).append(score_small[r["i"]])
    cat_lines = ["| mærke | kategori | n | lille models kvalitet |", "|---|---|---:|---:|"]
    for (label, cat), v in sorted(by_cat.items()):
        cat_lines.append(f"| {label} | {cat} | {len(v)} | {np.mean(v):.0%} |")

    spent = sum(d["usd"] for d in (*big.values(), *small.values(), *judge.values(), *cls.values()))
    truncated = sum(d["finish"] == "length" for d in (*big.values(), *small.values()))
    md = f"""# Smart routing: evaluering

{n} danske forespørgsler ({hard_hand.sum()} svære og {n - hard_hand.sum()} lette efter håndmærke), `evals/routing/eval.tsv`.
Svar fra `{BIG}` (stor) og `{SMALL}` (lille), dommer `{JUDGE}`. Alle kald gennem gatewayen.
Generér igen med `uv run python evals/routing/run.py report`.

Kvalitet = gennemsnitlig score for svarene, hvor den store models svar er reference (1 = lige så godt,
0,5 = lidt dårligere, 0 = klart dårligere). "Klart dårligere svar" = andel forespørgsler, hvor brugeren fik
et svar, dommeren kaldte klart dårligere. Parenteser er 95 %-konfidensintervaller (bootstrap over
forespørgsler, {BOOT} gentagelser). Latenstid er hele kaldet uden streaming, inkl. klassifikator.

{chr(10).join(table)}

Klassifikatorer mod håndmærker: LLM: {agree(hard_llm)}. Lokal: {agree(hard_loc)}.
Klassifikatorens egen tid: LLM median {np.median(cls_ms):.0f} ms, lokal median {np.median(loc_ms):.0f} ms.

## Den lille models kvalitet pr. kategori

{chr(10).join(cat_lines)}

Brugt i alt: {spent:.2f} USD. Svar afkortet ved max_tokens ({ANSWER_MAX_TOKENS}): {truncated}.
Domme, der ikke kunne læses (talt som 0,5): {unparsed}.
"""
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(md, encoding="utf-8")
    print(md)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("estimate")
    r = sub.add_parser("run")
    r.add_argument("--yes", action="store_true", help="confirm that this spends money")
    r.add_argument("--max-usd", type=float, required=True)
    rep = sub.add_parser("report")
    rep.add_argument("--out", default="docs/routing-eval.md")
    args = ap.parse_args()
    if args.cmd == "estimate":
        asyncio.run(estimate())
    elif args.cmd == "run":
        if not args.yes:
            raise SystemExit("this calls paid APIs: add --yes")
        asyncio.run(run(args.max_usd))
    else:
        asyncio.run(report(args.out))


if __name__ == "__main__":
    main()
