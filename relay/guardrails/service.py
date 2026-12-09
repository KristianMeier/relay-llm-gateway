"""Guardrails around a chat request.

    request  -> mask personal data (CPR, e-mail, phone, card) with placeholders
                such as [CPR_1], kept per request in a Vault (memory only)
    provider, cache, call log only ever see the masked text
    answer   -> output rules (block / mask) on the model's own text,
                then the placeholders are swapped back (if restore is on)

The vault is never stored or logged. Because the cache holds the masked
answer, two requests that differ only in personal data share a cache entry,
and each gets its own values back.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field

from relay.config import GuardrailsConfig, OutputRule
from relay.guardrails.detectors import LABELS, Span, find

PLACEHOLDER = re.compile(r"\[(" + "|".join(LABELS.values()) + r")_(\d+)\]")


def _normalized(span: Span) -> str:
    if span.kind == "email":
        return span.text.lower()
    digits = re.sub(r"\D", "", span.text)
    if span.kind == "phone" and len(digits) > 8:
        digits = digits[-8:]       # +45 / 0045 prefix
    return digits


class Vault:
    """Placeholder <-> real value for one request. The same value gets the
    same placeholder however it is written (0101901234 and 010190-1234)."""

    def __init__(self):
        self._by_value: dict[tuple[str, str], str] = {}
        self._originals: dict[str, str] = {}
        self._counts: dict[str, int] = {}

    def placeholder(self, span: Span) -> str:
        key = (span.kind, _normalized(span))
        if key not in self._by_value:
            n = self._counts.get(span.kind, 0) + 1
            self._counts[span.kind] = n
            ph = f"[{LABELS[span.kind]}_{n}]"
            self._by_value[key] = ph
            self._originals[ph] = span.text
        return self._by_value[key]

    def restore(self, text: str) -> str:
        if not self._originals or not text:
            return text
        return PLACEHOLDER.sub(lambda m: self._originals.get(m.group(0), m.group(0)), text)

    @property
    def counts(self) -> dict[str, int]:
        return dict(self._counts)

    def __len__(self) -> int:
        return len(self._originals)


@dataclass
class Hit:
    start: int
    end: int
    rule: OutputRule
    kind: str = ""


def _replace_spans(text: str, spans: list[tuple[int, int, str]]) -> str:
    out, pos = [], 0
    for start, end, repl in sorted(spans):
        out.append(text[pos:start])
        out.append(repl)
        pos = end
    out.append(text[pos:])
    return "".join(out)


class Guardrails:
    def __init__(self, config: GuardrailsConfig):
        self.config = config
        self.kinds = tuple(config.entities)
        self._patterns = {r.name: re.compile(r.pattern) for r in config.output_rules if r.type == "regex" and r.pattern}

    # -- input --------------------------------------------------------------

    def mask_text(self, text: str, vault: Vault) -> str:
        spans = find(text, self.kinds)
        if not spans:
            return text
        return _replace_spans(text, [(s.start, s.end, vault.placeholder(s)) for s in spans])

    def redact(self, text: str | None) -> str | None:
        """Mask without a vault, for text that is only ever logged (errors)."""
        if not text:
            return text
        return _replace_spans(text, [(s.start, s.end, f"[{LABELS[s.kind]}]") for s in find(text, self.kinds)])

    def mask_request(self, body: dict) -> tuple[dict, "GuardSession"]:
        vault = Vault()
        masked = copy.deepcopy(body)
        for m in masked.get("messages") or []:
            content = m.get("content")
            if isinstance(content, str):
                m["content"] = self.mask_text(content, vault)
            elif isinstance(content, list):
                for part in content:
                    if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                        part["text"] = self.mask_text(part["text"], vault)
            for call in m.get("tool_calls") or []:
                fn = call.get("function") or {}
                if isinstance(fn.get("arguments"), str):
                    fn["arguments"] = self.mask_text(fn["arguments"], vault)
        return masked, GuardSession(self, vault)

    # -- output -------------------------------------------------------------

    def hits(self, text: str) -> list[Hit]:
        found: list[Hit] = []
        for rule in self.config.output_rules:
            if rule.type == "pii":
                found += [Hit(s.start, s.end, rule, s.kind) for s in find(text, tuple(rule.entities))]
            elif rule.name in self._patterns:
                found += [Hit(m.start(), m.end(), rule) for m in self._patterns[rule.name].finditer(text) if m.end() > m.start()]
        return sorted(found, key=lambda h: h.start)

    @staticmethod
    def mask_label(hit: Hit) -> str:
        return f"[{LABELS[hit.kind]}]" if hit.kind else "[FJERNET]"


@dataclass
class GuardSession:
    """One request's guardrail state."""

    guard: Guardrails
    vault: Vault
    fired: list[str] = field(default_factory=list)   # "block:<rule>" / "mask:<rule>"

    @property
    def blocked(self) -> bool:
        return any(f.startswith("block:") for f in self.fired)

    def _note(self, action: str, rule: str) -> None:
        tag = f"{action}:{rule}"
        if tag not in self.fired:
            self.fired.append(tag)

    def headers(self) -> dict:
        h = {"x-relay-pii-masked": str(len(self.vault))}
        if self.fired:
            h["x-relay-guardrail"] = ",".join(self.fired)
        return h

    def restore(self, text: str) -> str:
        return self.vault.restore(text) if self.guard.config.restore else text

    def check_text(self, text: str) -> tuple[str, bool]:
        """Apply the output rules to a whole answer. Returns (text, blocked)."""
        hits = self.guard.hits(text)
        if not hits:
            return text, False
        block = next((h for h in hits if h.rule.action == "block"), None)
        if block:
            self._note("block", block.rule.name)
            return text, True
        spans, last_end = [], -1
        for h in hits:
            if h.start >= last_end:
                spans.append((h.start, h.end, self.guard.mask_label(h)))
                last_end = h.end
                self._note("mask", h.rule.name)
        return _replace_spans(text, spans), False

    def process_completion(self, completion: dict) -> tuple[dict | None, dict]:
        """Returns (what the cache may store: checked but still masked, or
        None if blocked; what the client gets)."""
        checked = copy.deepcopy(completion)
        for choice in checked.get("choices") or []:
            msg = choice.get("message") or {}
            if isinstance(msg.get("content"), str):
                text, blocked = self.check_text(msg["content"])
                if blocked:
                    msg["content"] = self.guard.config.block_message
                    msg.pop("tool_calls", None)
                    choice["finish_reason"] = "content_filter"
                    return None, checked
                msg["content"] = text
        final = copy.deepcopy(checked)
        for choice in final.get("choices") or []:
            msg = choice.get("message") or {}
            if isinstance(msg.get("content"), str):
                msg["content"] = self.restore(msg["content"])
            for call in msg.get("tool_calls") or []:
                fn = call.get("function") or {}
                if isinstance(fn.get("arguments"), str):
                    fn["arguments"] = self.restore(fn["arguments"])
        return checked, final

    def stream_filter(self) -> "StreamFilter":
        return StreamFilter(self)


class StreamFilter:
    """Output rules and restore for a stream. It holds back the last HOLD
    characters, so a CPR number or placeholder split over two chunks is
    still seen whole. The cost: text reaches the client ~HOLD characters
    later than it would without guardrails."""

    HOLD = 48
    CONTEXT = 64   # look-behind kept for the detectors' context rules

    def __init__(self, session: GuardSession):
        self.s = session
        self.raw = ""
        self.done = 0      # raw[:done] has been handled
        self.changed = False   # a mask rule rewrote something (don't cache the raw answer)

    @property
    def blocked(self) -> bool:
        return self.s.blocked

    def feed(self, text: str) -> str:
        if not text:
            return ""
        self.raw += text
        return self._emit(final=False)

    def flush(self) -> str:
        return self._emit(final=True)

    def _emit(self, final: bool) -> str:
        if self.blocked:
            return ""
        cut = len(self.raw) if final else len(self.raw) - self.HOLD
        if cut <= self.done:
            return ""
        base = max(0, self.done - self.CONTEXT)
        window = self.raw[base:]
        hits = [h for h in self.s.guard.hits(window) if h.end + base > self.done]
        spans = [(h.start + base, h.end + base) for h in hits]
        spans += [(m.start() + base, m.end() + base) for m in PLACEHOLDER.finditer(window)]
        if not final:
            for start, end in spans:          # never cut through a match
                if start < cut < end:
                    cut = start
            if cut <= self.done:
                return ""
        todo = [h for h in hits if h.start + base < cut]
        block = next((h for h in todo if h.rule.action == "block"), None)
        if block:
            self.s._note("block", block.rule.name)
            return ""
        repl, last_end = [], self.done
        for h in todo:
            start, end = h.start + base, h.end + base
            if start >= last_end:
                repl.append((start - self.done, end - self.done, self.s.guard.mask_label(h)))
                last_end = end
                self.s._note("mask", h.rule.name)
                self.changed = True
        out = _replace_spans(self.raw[self.done:cut], repl)
        self.done = cut
        return self.s.restore(out)
