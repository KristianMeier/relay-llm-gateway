"""Train the local easy/hard classifier for the `auto` alias.

Data: evals/routing/train.tsv (160 hand-labelled Danish requests, 80/80).
The eval set (eval.tsv) is never used for training or for choosing the
regularisation; it is only scored at the end for information.

    uv run python evals/routing/train_classifier.py [--out relay/routing/easy_hard.json]
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from relay.cache.embeddings import FastEmbedder  # noqa: E402
from relay.routing.smart_router import LocalModel, featurize, train_logreg  # noqa: E402

HERE = Path(__file__).parent
MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


def read(name: str) -> tuple[list[str], np.ndarray]:
    with open(HERE / name, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    return [r["prompt"] for r in rows], np.array([r["label"] == "hard" for r in rows], dtype=np.float64)


def scores(y: np.ndarray, p: np.ndarray) -> dict:
    pred = p >= 0.5
    tp, fp = float(((pred == 1) & (y == 1)).sum()), float(((pred == 1) & (y == 0)).sum())
    fn = float(((pred == 0) & (y == 1)).sum())
    return {"accuracy": float((pred == y).mean()), "hard_precision": tp / max(1, tp + fp),
            "hard_recall": tp / max(1, tp + fn)}


def cv(X: np.ndarray, y: np.ndarray, l2: float, folds: int = 5, seed: int = 0) -> float:
    idx = np.random.default_rng(seed).permutation(len(y))
    acc = []
    for k in range(folds):
        test = idx[k::folds]
        train = np.setdiff1d(idx, test)
        w, b = train_logreg(X[train], y[train], l2=l2)
        acc.append(scores(y[test], 1 / (1 + np.exp(-(X[test] @ w + b))))["accuracy"])
    return float(np.mean(acc))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "relay/routing/easy_hard.json"))
    args = ap.parse_args()
    embedder = FastEmbedder.shared(MODEL, os.environ.get("FASTEMBED_CACHE_PATH"))
    texts, y = read("train.tsv")
    X = await featurize(embedder, texts)

    grid = {l2: cv(X, y, l2) for l2 in (1e-4, 1e-3, 1e-2, 1e-1)}
    best = max(grid, key=grid.get)
    for l2, acc in grid.items():
        print(f"l2={l2:g}: 5-fold CV accuracy {acc:.3f}{'  <- chosen' if l2 == best else ''}")
    w, b = train_logreg(X, y, l2=best)

    eval_texts, eval_y = read("eval.tsv")
    eval_scores = scores(eval_y, 1 / (1 + np.exp(-(await featurize(embedder, eval_texts) @ w + b))))
    model = LocalModel(w, b, MODEL, meta={
        "trained_on": "evals/routing/train.tsv", "n": len(y), "l2": best, "cv_accuracy": grid[best],
        "eval_vs_hand_labels": eval_scores,
    })
    model.save(args.out)
    print("eval.tsv vs hand labels:", {k: round(v, 3) for k, v in eval_scores.items()})
    print("saved", args.out)


if __name__ == "__main__":
    asyncio.run(main())
