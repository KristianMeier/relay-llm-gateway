"""Choose the semantic-cache threshold from numbers.

Data (Danish, hand-written):
  dataset.jsonl  50 groups: a cached question ("base"), 2 paraphrases that
                 should get the cached answer, 1 hard negative that looks
                 alike but needs a different answer.
  unrelated.txt  30 questions unlike anything cached.

Method: all 50 base questions are put in the cache. Every other question is
looked up (best cosine match among the bases). At threshold t a lookup is a
hit if the best score >= t. A hit is RIGHT if a paraphrase matched its own
base, otherwise WRONG (a hard negative or unrelated question got a cached
answer, or a paraphrase got another question's answer).

The threshold is chosen on the dev half (odd group ids, every other unrelated
question) as the lowest t with no wrong hits on dev, and reported on the test
half, which played no part in the choice.

    uv run python evals/semantic_cache/run.py [--model NAME] [--out docs/semantic-cache-eval.md]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from relay.cache.embeddings import FastEmbedder  # noqa: E402

HERE = Path(__file__).parent
THRESHOLDS = [0.70, 0.75, 0.80, 0.85, 0.88, 0.90, 0.92, 0.94, 0.95, 0.96, 0.97, 0.98]


@dataclass
class Query:
    text: str
    kind: str  # paraphrase | negative | unrelated
    group: int | None  # the base it should match (paraphrases only)
    split: str  # dev | test
    best_group: int = -1
    score: float = 0.0


def load() -> tuple[list[tuple[int, str]], list[Query]]:
    bases, queries = [], []
    for line in (HERE / "dataset.jsonl").read_text(encoding="utf-8").splitlines():
        g = json.loads(line)
        split = "dev" if g["id"] % 2 else "test"
        bases.append((g["id"], g["base"]))
        queries += [Query(p, "paraphrase", g["id"], split) for p in g["paraphrases"]]
        queries += [Query(n, "negative", None, split) for n in g["negatives"]]
    unrelated = [t for t in (HERE / "unrelated.txt").read_text(encoding="utf-8").splitlines() if t.strip()]
    queries += [Query(t, "unrelated", None, "dev" if i % 2 == 0 else "test") for i, t in enumerate(unrelated)]
    return bases, queries


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 1.0
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return max(0.0, centre - half), min(1.0, centre + half)


def stats(queries: list[Query], t: float) -> dict:
    hits = [q for q in queries if q.score >= t]
    right = [q for q in hits if q.kind == "paraphrase" and q.best_group == q.group]
    wrong = len(hits) - len(right)
    paraphrases = [q for q in queries if q.kind == "paraphrase"]
    return {
        "t": t, "n": len(queries), "hits": len(hits), "right": len(right), "wrong": wrong,
        "hit_rate": len(hits) / len(queries),
        "recall": len(right) / len(paraphrases),
        "wrong_share": wrong / len(hits) if hits else 0.0,
        "wrong_ci": wilson(wrong, len(hits)),
        "neg_hits": sum(q.kind == "negative" for q in hits),
        "unrel_hits": sum(q.kind == "unrelated" for q in hits),
    }


def pct(x: float) -> str:
    return f"{100 * x:.0f} %"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
    ap.add_argument("--out", default="docs/semantic-cache-eval.md")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    bases, queries = load()
    embedder = FastEmbedder(args.model, os.environ.get("FASTEMBED_CACHE_PATH"))
    base_vecs = embedder.embed_sync([b for _, b in bases])
    q_vecs = embedder.embed_sync([q.text for q in queries])
    scores = q_vecs @ base_vecs.T
    for q, row in zip(queries, scores):
        i = int(np.argmax(row))
        q.best_group, q.score = bases[i][0], float(row[i])

    dev = [q for q in queries if q.split == "dev"]
    test = [q for q in queries if q.split == "test"]
    dev_rows = [stats(dev, t) for t in THRESHOLDS]
    chosen = next((r["t"] for r in dev_rows if r["wrong"] == 0), THRESHOLDS[-1])
    test_rows = [stats(test, t) for t in THRESHOLDS]
    all_rows = [stats(queries, t) for t in THRESHOLDS]

    def table(rows):
        out = ["| tærskel | hit rate | fanget af parafraser | forkerte hits | heraf svære negativer / urelaterede |",
               "|---:|---:|---:|---:|---:|"]
        for r in rows:
            mark = " **←**" if r["t"] == chosen else ""
            lo, hi = r["wrong_ci"]
            wrong = f"{r['wrong']} af {r['hits']} ({pct(r['wrong_share'])}, 95 %-CI {pct(lo)}–{pct(hi)})"
            out.append(f"| {r['t']:.2f}{mark} | {pct(r['hit_rate'])} | {pct(r['recall'])} | {wrong} | "
                       f"{r['neg_hits']} / {r['unrel_hits']} |")
        return "\n".join(out)

    by_kind = {}
    for kind in ("paraphrase", "negative", "unrelated"):
        s = np.array([q.score for q in queries if q.kind == kind])
        by_kind[kind] = (s.min(), np.median(s), s.max())
    near = sorted((q for q in queries if q.kind != "paraphrase"), key=lambda q: -q.score)[:5]
    missed = sorted((q for q in queries if q.kind == "paraphrase"), key=lambda q: q.score)[:5]
    base_text = dict(bases)

    md = f"""# Semantisk cache: valg af tærskel

Model: `{args.model}` (lokal, fastembed). {len(bases)} spørgsmål i cachen,
{len(queries)} opslag: {sum(q.kind == 'paraphrase' for q in queries)} parafraser (skal ramme),
{sum(q.kind == 'negative' for q in queries)} svære negativer og {sum(q.kind == 'unrelated' for q in queries)} urelaterede (skal ikke ramme).
Genereret af `evals/semantic_cache/run.py`.

**Hit rate** = andel af alle opslag, der besvares fra cachen. **Fanget af
parafraser** = andel af parafraserne, der får deres eget svar. **Forkerte
hits** = hits, hvor brugeren får svaret på et andet spørgsmål.

Tærsklen vælges på dev-halvdelen (laveste tærskel uden forkerte hits) og
måles på test-halvdelen, som ikke indgik i valget. **Valgt: {chosen:.2f}.**

## Test-halvdel ({len(test)} opslag)

{table(test_rows)}

## Dev-halvdel ({len(dev)} opslag, brugt til valget)

{table(dev_rows)}

## Hele sættet ({len(queries)} opslag)

{table(all_rows)}

## Score-fordeling (bedste match)

| type | min | median | maks |
|---|---:|---:|---:|
""" + "\n".join(f"| {k} | {v[0]:.3f} | {v[1]:.3f} | {v[2]:.3f} |" for k, v in by_kind.items()) + """

## Tætteste forkerte match

| score | opslag | matchede cachet spørgsmål |
|---:|---|---|
""" + "\n".join(f"| {q.score:.3f} | {q.text} | {base_text[q.best_group]} |" for q in near) + """

## Parafraser med lavest score

| score | opslag | burde matche |
|---:|---|---|
""" + "\n".join(f"| {q.score:.3f} | {q.text} | {base_text[q.group]} |" for q in missed) + "\n"

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(md, encoding="utf-8")
    print(md)


if __name__ == "__main__":
    main()
