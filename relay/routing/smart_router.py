"""Smart routing: the `auto` alias sends easy requests to a cheap model and
hard ones to a strong model.

Two classifiers:

- `llm`: asks the cheap model "EASY or HARD?" (one extra call, ~1 output
  token). Costs a little and adds the latency of a short call.
- `local`: logistic regression on a sentence embedding (the same local model
  as the semantic cache) plus a few text features. Trained on labelled data by
  `evals/routing/train_classifier.py`; costs nothing, ~0.1 s on CPU.

Only the last user message is classified: that is where the task is.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from relay.cache.embeddings import Embedder
from relay.config import SmartRoutingConfig, Target
from relay.errors import BadRequest, RelayError

log = logging.getLogger("relay.routing")

MAX_CHARS = 2000

LLM_SYSTEM = (
    "You route requests to either a small, fast language model or a large, strong one. "
    "Answer with exactly one word.\n"
    "EASY: a small model answers it fully and correctly: facts, definitions, short translations, "
    "simple rewrites or proofreading, classification, formatting, simple arithmetic, basic code "
    "questions, greetings.\n"
    "HARD: it needs multi-step reasoning or proof, non-trivial math, writing or reviewing real code, "
    "system design, careful analysis of trade-offs, legal/medical/financial nuance, or long, "
    "high-quality writing."
)


def task_text(body: dict) -> str:
    """The text of the last user message (text parts only)."""
    for m in reversed(body.get("messages") or []):
        if m.get("role") != "user":
            continue
        content = m.get("content")
        if isinstance(content, str):
            return content[:MAX_CHARS]
        if isinstance(content, list):
            return " ".join(p.get("text", "") for p in content
                            if isinstance(p, dict) and p.get("type") == "text")[:MAX_CHARS]
    return ""


_CODE = re.compile(r"[{}();=<>\[\]]|def |class |SELECT |function ")
_NUM = re.compile(r"\d")
FEATURE_NAMES = ["log_chars", "words_div_50", "digit_share", "code_chars", "sentences", "questions"]


def text_features(text: str) -> np.ndarray:
    words = text.split()
    return np.array([
        math.log1p(len(text)) / 8,
        len(words) / 50,
        len(_NUM.findall(text)) / max(1, len(text)) * 10,
        min(1.0, len(_CODE.findall(text)) / 5),
        min(1.0, text.count(".") / 5),
        min(1.0, text.count("?") / 3),
    ], dtype=np.float32)


async def featurize(embedder: Embedder, texts: list[str]) -> np.ndarray:
    emb = await embedder.embed(texts)
    return np.hstack([emb, np.vstack([text_features(t) for t in texts])])


def train_logreg(X: np.ndarray, y: np.ndarray, *, l2: float = 1e-2, lr: float = 0.5,
                 epochs: int = 2000) -> tuple[np.ndarray, float]:
    """Plain gradient descent on the regularised log loss. Small data, no deps."""
    w, b = np.zeros(X.shape[1]), 0.0
    for _ in range(epochs):
        p = 1 / (1 + np.exp(-(X @ w + b)))
        g = p - y
        w -= lr * (X.T @ g / len(y) + l2 * w)
        b -= lr * g.mean()
    return w, float(b)


@dataclass
class LocalModel:
    weights: np.ndarray
    bias: float
    embedding_model: str
    meta: dict = field(default_factory=dict)

    def proba(self, X: np.ndarray) -> np.ndarray:
        return 1 / (1 + np.exp(-(X @ self.weights + self.bias)))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps({
            "embedding_model": self.embedding_model, "feature_names": FEATURE_NAMES,
            "bias": self.bias, "weights": [round(float(x), 6) for x in self.weights], "meta": self.meta,
        }, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "LocalModel":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(np.array(raw["weights"], dtype=np.float32), raw["bias"], raw["embedding_model"],
                   raw.get("meta", {}))


@dataclass
class Decision:
    label: str            # easy | hard
    alias: str            # where the request goes
    source: str           # llm | local | fallback
    p_hard: float | None = None
    latency_ms: float = 0.0
    target: Target | None = None   # the classifier's own call (llm), for billing
    usage: dict | None = None

    def headers(self) -> dict:
        h = {"x-relay-route": f"{self.label}:{self.source}"}
        if self.p_hard is not None:
            h["x-relay-route-score"] = f"{self.p_hard:.3f}"
        return h


class SmartRouter:
    def __init__(self, config: SmartRoutingConfig, gateway, embedder: Embedder | None = None,
                 model: LocalModel | None = None):
        self.config = config
        self.gateway = gateway
        self.embedder = embedder
        self.model = model
        for name in (config.easy, config.hard, config.llm_alias):
            if not gateway.settings.resolve(name):
                raise ValueError(f"smart_routing refers to unknown alias '{name}'")

    def handles(self, body: dict) -> bool:
        return body.get("model") == self.config.alias

    async def classify(self, body: dict, *, method: str | None = None) -> Decision:
        method = method or self.config.classifier
        t0 = time.perf_counter()
        text = task_text(body)
        try:
            if not text.strip():
                raise BadRequest("nothing to classify")
            if method == "llm":
                d = await self._llm(text)
            else:
                d = await self._local(text)
        except (RelayError, ValueError, OSError) as exc:
            log.warning("classifier failed, routing to %s: %s", self.config.on_error,
                        getattr(exc, "message", exc))
            d = self._decision(self.config.on_error, "fallback")
        d.latency_ms = (time.perf_counter() - t0) * 1000
        return d

    async def route(self, body: dict) -> tuple[dict, Decision]:
        d = await self.classify(body)
        return {**body, "model": d.alias}, d

    def _decision(self, label: str, source: str, **kw) -> Decision:
        alias = self.config.hard if label == "hard" else self.config.easy
        return Decision(label, alias, source, **kw)

    async def _llm(self, text: str) -> Decision:
        result, target, _ = await self.gateway.chat({
            # One word. Thinking is on by default on Haiku 5.5 and would use up
            # max_tokens before the answer. 16 is the lowest OpenAI accepts.
            "model": self.config.llm_alias, "max_tokens": 16, "reasoning_effort": "none",
            "messages": [{"role": "system", "content": LLM_SYSTEM},
                         {"role": "user", "content": f"<request>\n{text}\n</request>\nEASY or HARD?"}],
        })
        answer = (result["choices"][0]["message"].get("content") or "").strip().upper()
        if "HARD" in answer:
            label = "hard"
        elif "EASY" in answer:
            label = "easy"
        else:
            log.warning("classifier said %r; routing to %s", answer[:20], self.config.on_error)
            label = self.config.on_error
        return self._decision(label, "llm", target=target, usage=result.get("usage"))

    async def _local(self, text: str) -> Decision:
        if self.model is None or self.embedder is None:
            raise ValueError("no local classifier loaded")
        p = float(self.model.proba(await featurize(self.embedder, [text]))[0])
        return self._decision("hard" if p >= self.config.hard_threshold else "easy", "local", p_hard=p)
