"""Precision and recall of the PII masker on Danish sentences.

    uv run python evals/guardrails/run.py

Each template in sentences.txt is filled VARIANTS times with generated values
in varied formats (seeded, so the run is repeatable). Templates alternate
between a dev half and a test half; README reports the test half.

Scoring is per entity: a found span counts only if it has the exact start,
end and type of a gold span (strict). "Masked" also counts a gold value as
handled if any found span covers it, whatever the type: for privacy that is
what matters.
"""

from __future__ import annotations

import random
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from relay.guardrails.detectors import find  # noqa: E402

HERE = Path(__file__).parent
VARIANTS = 3
SLOT = re.compile(r"\{(cpr|email|phone|card)\}")
KINDS = ["cpr", "email", "phone", "card"]
NAMES_DA = {"cpr": "CPR", "email": "E-mail", "phone": "Telefon", "card": "Kort"}

FIRST = ["mette", "lars", "søren", "anne", "mads", "freja", "ib", "karen", "jens", "aisha", "mohammed", "ole"]
LAST = ["hansen", "nielsen", "jensen", "ågård", "pedersen", "møller", "olsen", "khan", "larsen", "bæk"]
DOMAINS = ["example.dk", "example.com", "eksempel.dk", "mail.example.org", "firma.example", "test.example.net"]
# Published test card numbers (payment providers' documentation), never real cards.
CARDS = ["4111111111111111", "4242424242424242", "4000056655665556", "5555555555554444", "2223003122003222",
         "5200828282828210", "378282246310005", "6011111111111117", "3056930009020004", "4012888888881881",
         "5105105105105100", "371449635398431"]


def gen_cpr(r: random.Random) -> str:
    day, month, year = r.randint(1, 28), r.randint(1, 12), r.randint(0, 99)
    if r.random() < 0.05:
        day += 60
    digits = f"{day:02d}{month:02d}{year:02d}"
    tail = f"{r.randint(0, 9999):04d}"
    return r.choices([f"{digits}-{tail}", f"{digits}{tail}", f"{digits} {tail}"], [0.6, 0.25, 0.15])[0]


def gen_phone(r: random.Random) -> str:
    d = str(r.randint(2, 9)) + "".join(str(r.randint(0, 9)) for _ in range(7))
    pairs = " ".join(d[i:i + 2] for i in range(0, 8, 2))
    return r.choice([d, pairs, f"{d[:4]} {d[4:]}", f"+45 {pairs}", f"+45{d}", f"0045 {d}", f"(+45) {pairs}",
                     "-".join(d[i:i + 2] for i in range(0, 8, 2))])


def gen_email(r: random.Random) -> str:
    f, l = r.choice(FIRST), r.choice(LAST)
    local = r.choice([f"{f}.{l}", f"{f}{l}{r.randint(1, 99)}", f"{f[0]}.{l}+kvittering", f"{f}_{l}", f"{f}"])
    email = f"{local}@{r.choice(DOMAINS)}"
    return email.upper() if r.random() < 0.1 else email


def gen_card(r: random.Random) -> str:
    n = r.choice(CARDS)
    if len(n) == 15:  # Amex groups 4-6-5
        groups = [n[:4], n[4:10], n[10:]]
    elif len(n) == 14:
        groups = [n[:4], n[4:10], n[10:]]
    else:
        groups = [n[i:i + 4] for i in range(0, len(n), 4)]
    return r.choice([" ".join(groups), "-".join(groups), n])


GEN = {"cpr": gen_cpr, "phone": gen_phone, "email": gen_email, "card": gen_card}


def build() -> list[dict]:
    templates = [line.rstrip("\n") for line in (HERE / "sentences.txt").read_text(encoding="utf-8").splitlines()
                 if line.strip() and not line.startswith("#")]
    rows = []
    for t_idx, template in enumerate(templates):
        variants = VARIANTS if SLOT.search(template) else 1
        for v in range(variants):
            r = random.Random(f"{t_idx}-{v}")
            text, gold, pos = "", [], 0
            for m in SLOT.finditer(template):
                text += template[pos:m.start()]
                value = GEN[m.group(1)](r)
                gold.append((len(text), len(text) + len(value), m.group(1)))
                text += value
                pos = m.end()
            text += template[pos:]
            rows.append({"split": "dev" if t_idx % 2 == 0 else "test", "text": text, "gold": gold,
                         "template": t_idx})
    return rows


def score(rows: list[dict]) -> tuple[dict, list[str]]:
    tp, fp, fn, masked, n_gold = Counter(), Counter(), Counter(), Counter(), Counter()
    errors = []
    for row in rows:
        pred = [(s.start, s.end, s.kind) for s in find(row["text"])]
        gold = set(row["gold"])
        for p in pred:
            if p in gold:
                tp[p[2]] += 1
            else:
                fp[p[2]] += 1
                errors.append(f"FP {p[2]:5} {row['text'][p[0]:p[1]]!r:28} i: {row['text']}")
        for g in gold:
            n_gold[g[2]] += 1
            if g not in pred:
                fn[g[2]] += 1
                errors.append(f"FN {g[2]:5} {row['text'][g[0]:g[1]]!r:28} i: {row['text']}")
            if any(p[0] <= g[0] and p[1] >= g[1] for p in pred):
                masked[g[2]] += 1
    result = {}
    for k in KINDS + ["alle"]:
        keys = KINDS if k == "alle" else [k]
        t, f_p, f_n = (sum(c[x] for x in keys) for c in (tp, fp, fn))
        result[k] = {
            "gold": sum(n_gold[x] for x in keys), "tp": t, "fp": f_p, "fn": f_n,
            "precision": t / (t + f_p) if t + f_p else 1.0,
            "recall": t / (t + f_n) if t + f_n else 1.0,
            "masked": sum(masked[x] for x in keys) / max(1, sum(n_gold[x] for x in keys)),
        }
    return result, errors


def table(result: dict) -> list[str]:
    lines = ["| Type | Værdier | Fundet korrekt | Falske fund | Overset | Præcision | Recall | Maskeret |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for k, r in result.items():
        name = "**Alle**" if k == "alle" else NAMES_DA[k]
        lines.append(f"| {name} | {r['gold']} | {r['tp']} | {r['fp']} | {r['fn']} | {r['precision']:.1%} | "
                     f"{r['recall']:.1%} | {r['masked']:.1%} |")
    return lines


def main() -> None:
    rows = build()
    out = ["# Guardrails: præcision og recall for maskering", "",
           "Genereret af `evals/guardrails/run.py`. Sætningerne står i `evals/guardrails/sentences.txt`; "
           f"hver skabelon med pladsholdere er udfyldt {VARIANTS} gange med genererede værdier i forskellige "
           "formater. Alle værdier er opdigtede, og kortnumrene er offentlige testnumre.", "",
           "Strengt: et fund tæller kun, hvis start, slut og type passer præcist. "
           "*Maskeret* tæller en værdi som skjult, hvis et fund dækker den, uanset type.", ""]
    for split in ("test", "dev"):
        part = [r for r in rows if r["split"] == split]
        n_neg = sum(1 for r in part if not r["gold"])
        result, errors = score(part)
        title = "Testhalvdel (tallene i README)" if split == "test" else "Udviklingshalvdel"
        out += [f"## {title}", "", f"{len(part)} sætninger, heraf {n_neg} uden persondata (svære negative).", ""]
        out += table(result)
        out += ["", "Fejl:", "", "```"] + (errors or ["ingen"]) + ["```", ""]
        print(f"\n{split}: {len(part)} sætninger")
        print("\n".join(table(result)))
        print("\n".join(errors))
    path = ROOT / "docs" / "guardrails-eval.md"
    path.write_text("\n".join(out), encoding="utf-8")
    print(f"\nskrevet: {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
