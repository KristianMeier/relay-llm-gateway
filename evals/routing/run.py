"""Evaluate smart routing on 200 mixed Danish requests (evals/routing/eval.tsv).

Strategies compared: always big (Sonnet 5.5), always small (Haiku 5.5),
auto with the LLM classifier (Haiku judges EASY/HARD), auto with the local
classifier, and routing by the hand labels (an upper bound for a classifier).

Quality: GPT-6.2 Sol compares the small model's answer with the big model's
answer (shown as X and Y) and says which is better and by how much. It judges
every pair twice, once in each order, and the two scores are averaged: in the
pilot it picked X in 7 of the 7 pairs it did not call equal. Score for the small answer: 1 if as good or better, 0.5 if slightly
worse, 0 if clearly worse. The big model's answer is the reference, so
"always big" scores 1 by definition; an auto strategy scores 1 on requests it
sends to the big model and the judge's score on the rest. Each request's
answer is generated once per model and reused by every strategy (the
strategies differ only in which answer they pick), so the comparison is
paired and cheap.

The judge comes from another company than the two models it compares, so it
does not grade its own family. It sees only X and Y.

Every call goes through the gateway in-process (the real OpenRouter provider
from relay.yaml, retries), with caches off. The models run with their default
thinking effort and relay's default max_tokens, as a client of relay gets
them. Costs are what OpenRouter reports for each call (`usage.cost`).

Stages:
    uv run python evals/routing/run.py run --yes --max-usd 0.5 --pilot 10   # paid, 4 hard + 6 easy
    uv run python evals/routing/run.py estimate                             # free: cost of the rest
    uv run python evals/routing/run.py run --yes --max-usd 6                # paid, resumable
    uv run python evals/routing/run.py report            # tables + CIs -> docs/routing-eval.md

Results are saved per call in evals/routing/results/*.jsonl; re-running `run`
skips what is already there.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import csv
import json
import os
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

from relay.config import Settings, SmartRoutingConfig  # noqa: E402
from relay.errors import RelayError  # noqa: E402
from relay.gateway import Gateway  # noqa: E402
from relay.routing.smart_router import LocalModel, SmartRouter  # noqa: E402

HERE = Path(__file__).parent
RESULTS = HERE / "results"
BIG, SMALL, JUDGE = "anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5", "openai/gpt-6.2-sol"
VIA = {BIG: "openrouter-claude", SMALL: "openrouter-claude", JUDGE: "openrouter-gpt"}
# Thinking counts against max_tokens, so both limits leave room for it.
ANSWER_MAX_TOKENS = 16384   # default_max_tokens in relay.yaml
JUDGE_MAX_TOKENS = 2000
JUDGE_EFFORT = "low"
PARTS = {"big": ("Svar, stor model", BIG), "small": ("Svar, lille model", SMALL),
         "cls_llm": ("LLM-klassifikator", SMALL), "judge_x": ("Dommer, lille model vist først", JUDGE),
         "judge_y": ("Dommer, stor model vist først", JUDGE)}
CONCURRENCY = 4
PER_MINUTE = 17          # per model; OpenRouter allows new accounts 20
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
    s.smart_routing = SmartRoutingConfig(easy=f"{VIA[SMALL]}/{SMALL}", hard=f"{VIA[BIG]}/{BIG}",
                                         llm_alias=f"{VIA[SMALL]}/{SMALL}")
    return s


def pilot_rows(rows: list[dict], n: int) -> list[dict]:
    """n rows spread evenly over the file, with the file's share of hard ones."""
    out = []
    for label in ("hard", "easy"):
        group = [r for r in rows if r["label"] == label]
        k = round(n * len(group) / len(rows))
        out += [group[int((j + 0.5) * len(group) / k)] for j in range(k)]
    return out


def usd(s: Settings, model: str, usage: dict) -> float:
    if usage.get("cost") is not None:
        return float(usage["cost"])
    p = s.prices[model]
    return (usage.get("prompt_tokens", 0) * p.input_usd_per_mtok
            + usage.get("completion_tokens", 0) * p.output_usd_per_mtok) / 1e6


# -- estimate (free) -------------------------------------------------------------


def estimate() -> None:
    """What all requests will cost, from the ones already run (the pilot)."""
    rows = load_eval()
    parts = {name: done(name) for name in PARTS}
    have = [r for r in rows if all(r["i"] in d for d in parts.values())]
    if not have:
        raise SystemExit("nothing to estimate from: run `run --pilot 10` first")
    out = ["| del | model | pris pr. svær | pris pr. let | heraf tænke-tokens | i alt USD |", "|---|---|---:|---:|---:|---:|"]
    total = 0.0
    for name, d in parts.items():
        mean = {label: np.mean([d[r["i"]]["usd"] for r in have if r["label"] == label]) for label in ("hard", "easy")}
        whole = sum(mean[r["label"]] for r in rows)
        usage = [d[r["i"]]["usage"] or {} for r in have]
        think = sum((u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0 for u in usage)
        think /= max(1, sum(u.get("completion_tokens", 0) for u in usage))
        total += whole
        out.append(f"| {PARTS[name][0]} | {PARTS[name][1]} | {mean['hard']:.5f} | {mean['easy']:.5f} | {think:.0%} | {whole:.2f} |")
    out.append(f"| **I alt** | | | | | **{total:.2f}** |")
    md = "\n".join(out) + (f"\n\nOverslag for {len(rows)} forespørgsler, regnet ud fra {len(have)}, der er kørt. "
                          "Priserne er dem, OpenRouter har trukket.\n")
    print(md)


# -- run (paid) ------------------------------------------------------------------


class Pacer:
    """Starts at most PER_MINUTE calls a minute, evenly spread."""

    def __init__(self):
        self.next = 0.0

    async def wait(self) -> None:
        now = time.monotonic()
        at = max(now, self.next)
        self.next = at + 60 / PER_MINUTE
        await asyncio.sleep(at - now)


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


async def run(max_usd: float, pilot: int | None) -> None:
    s = settings()
    RESULTS.mkdir(exist_ok=True)
    gw = Gateway(s)
    router = SmartRouter(s.smart_routing, gw)
    ledger = Ledger(s, max_usd)
    rows = load_eval()
    if pilot:
        rows = pilot_rows(rows, pilot)
    sems = {m: asyncio.Semaphore(CONCURRENCY) for m in VIA}
    pacers = {m: Pacer() for m in VIA}
    failed: list[str] = []

    @contextlib.asynccontextmanager
    async def slot(model: str):
        async with sems[model]:
            await pacers[model].wait()
            yield

    async def each(name: str, todo: list[dict], call) -> None:
        """One failed request must not cancel the others: they are already
        being paid for. Run again to fill the holes."""
        async def one(r):
            try:
                await call(r)
            except RelayError as exc:
                failed.append(f"{name} {r['i']}: {exc.message[:200]}")
        todo = [r for r in todo if r["i"] not in done(name)]
        print(f"{name}: {len(todo)} to go")
        await asyncio.gather(*(one(r) for r in todo))

    print(f"already spent: {ledger.spent:.4f} USD; cap {max_usd} USD")

    async def answer(name: str, model: str, r: dict):
        async with slot(model):
            t0 = time.perf_counter()
            result, target, attempts = await gw.chat({
                "model": f"{VIA[model]}/{model}", "max_tokens": ANSWER_MAX_TOKENS,
                "messages": [{"role": "user", "content": r["prompt"]}]})
            ms = (time.perf_counter() - t0) * 1000
        choice = result["choices"][0]
        cost = usd(s, model, result["usage"])
        append(name, {"i": r["i"], "text": choice["message"].get("content") or "", "finish": choice["finish_reason"],
                      "usage": result["usage"], "usd": cost, "ms": ms, "served_by": result.get("provider") or target.provider,
                      "attempts": len(attempts)})
        ledger.add(cost)

    async def classify(r: dict):
        async with slot(SMALL):
            d = await router.classify({"messages": [{"role": "user", "content": r["prompt"]}]}, method="llm")
        cost = usd(s, SMALL, d.usage) if d.usage else 0.0
        if d.source != "llm":
            failed.append(f"cls_llm {r['i']}: the call failed")
            return
        append("cls_llm", {"i": r["i"], "label": d.label, "source": d.source, "ms": d.latency_ms,
                           "usage": d.usage, "usd": cost})
        ledger.add(cost)

    async def judge(name: str, r: dict, big: dict, small: dict):
        small_is_x = name == "judge_x"
        x, y = (small["text"], big["text"]) if small_is_x else (big["text"], small["text"])
        async with slot(JUDGE):
            result, _, _ = await gw.chat({
                "model": f"{VIA[JUDGE]}/{JUDGE}", "max_tokens": JUDGE_MAX_TOKENS,
                "reasoning_effort": JUDGE_EFFORT,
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
        append(name, {"i": r["i"], "small_is_x": small_is_x, "verdict": verdict, "raw": text[:500],
                         "score": score, "usage": result["usage"], "usd": cost})
        ledger.add(cost)

    try:
        async def small_model():
            await each("small", rows, lambda r: answer("small", SMALL, r))
            await each("cls_llm", rows, classify)

        await asyncio.gather(each("big", rows, lambda r: answer("big", BIG, r)), small_model())
        big, small = done("big"), done("small")
        ready = [r for r in rows if r["i"] in big and r["i"] in small]
        for name in ("judge_x", "judge_y"):
            await each(name, ready, lambda r, name=name: judge(name, r, big[r["i"]], small[r["i"]]))
    finally:
        await gw.aclose()
    print(f"done. total spent {ledger.spent:.4f} USD")
    if failed:
        raise SystemExit("run again, these failed:\n" + "\n".join(failed))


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
    big, small, cls, judge_x, judge_y = (done(k) for k in ("big", "small", "cls_llm", "judge_x", "judge_y"))
    missing = [k for k in PARTS if len(done(k)) < n]
    if missing:
        raise SystemExit(f"incomplete results: {missing}; run `run` first")
    loc_labels, loc_ms = await local_labels(rows)

    hard_hand = np.array([r["label"] == "hard" for r in rows])
    # Two verdicts per pair (one per order). Unparseable ones count as "slightly worse".
    both = np.array([[j[i]["score"] if j[i]["score"] is not None else np.nan for i in range(n)]
                     for j in (judge_x, judge_y)])
    unparsed = int(np.isnan(both).sum())
    both = np.nan_to_num(both, nan=0.5)
    score_small, bad_small = both.mean(0), (both == 0).mean(0)
    picked = [j[i]["verdict"].get("better") for j in (judge_x, judge_y) for i in range(n)]
    same_score = float((both[0] == both[1]).mean())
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
        bad = np.where(to_big, 0.0, bad_small)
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

    spent = sum(d["usd"] for k in PARTS for d in done(k).values())
    truncated = sum(d["finish"] == "length" for d in (*big.values(), *small.values()))
    md = f"""# Smart routing: evaluering

{n} danske forespørgsler ({hard_hand.sum()} svære og {n - hard_hand.sum()} lette efter håndmærke), `evals/routing/eval.tsv`.
Svar fra `{BIG}` (stor) og `{SMALL}` (lille), dommer `{JUDGE}`. Alle kald gik gennem gatewayen til OpenRouter.
Generér igen med `uv run python evals/routing/run.py report`.

Kvalitet = gennemsnitlig score for svarene, hvor den store models svar er reference (1 = lige så godt,
0,5 = lidt dårligere, 0 = klart dårligere). "Klart dårligere svar" = andel forespørgsler, hvor brugeren fik
et svar, dommeren kaldte klart dårligere. Dommeren så hvert par to gange, én gang i hver rækkefølge, og
tallene er gennemsnittet. Parenteser er 95 %-konfidensintervaller (bootstrap over
forespørgsler, {BOOT} gentagelser). Latenstid er hele kaldet uden streaming, inkl. klassifikator.

{chr(10).join(table)}

Klassifikatorer mod håndmærker: LLM: {agree(hard_llm)}. Lokal: {agree(hard_loc)}.
Klassifikatorens egen tid: LLM median {np.median(cls_ms):.0f} ms, lokal median {np.median(loc_ms):.0f} ms.

## Den lille models kvalitet pr. kategori

{chr(10).join(cat_lines)}

Brugt i alt: {spent:.2f} USD. Svar afkortet ved max_tokens ({ANSWER_MAX_TOKENS}): {truncated}.
Domme, der ikke kunne læses (talt som 0,5): {unparsed}.

Dommeren gav samme score i begge rækkefølger i {same_score:.0%} af parrene. Den valgte svaret, der stod først, {picked.count("X")} gange,
svaret, der stod sidst, {picked.count("Y")} gange, og kaldte dem lige gode {picked.count("same")} gange.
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
    r.add_argument("--pilot", type=int, help="only this many requests")
    rep = sub.add_parser("report")
    rep.add_argument("--out", default="docs/routing-eval.md")
    args = ap.parse_args()
    if args.cmd == "estimate":
        estimate()
    elif args.cmd == "run":
        if not args.yes:
            raise SystemExit("this calls paid APIs: add --yes")
        asyncio.run(run(args.max_usd, args.pilot))
    else:
        asyncio.run(report(args.out))


if __name__ == "__main__":
    main()
