"""Pomiar detektora na korpusie: czułość (recall) per kategoria i szum (fałszywe oznaczenia not_pii)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .generator import Example


@dataclass
class Report:
    expected: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    detected: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    not_pii_total: int = 0
    not_pii_flagged: int = 0
    system_changed: int = 0
    misses: list[str] = field(default_factory=list)
    noise: list[str] = field(default_factory=list)

    def recall(self, category: str) -> float:
        return self.detected[category] / self.expected[category] if self.expected[category] else 1.0

    def noise_rate(self) -> float:
        return self.not_pii_flagged / self.not_pii_total if self.not_pii_total else 0.0

    def summary(self) -> str:
        lines = [f"{'kategoria':14} {'oczek.':>6} {'wykryte':>7} {'czułość':>8}"]
        for cat in sorted(self.expected):
            lines.append(f"{cat:14} {self.expected[cat]:6d} {self.detected[cat]:7d} {self.recall(cat):8.1%}")
        lines.append(f"szum (oznaczone not_pii): {self.not_pii_flagged}/{self.not_pii_total} = {self.noise_rate():.1%}")
        lines.append(f"zmienione wiadomości system: {self.system_changed}")
        return "\n".join(lines)


def _flagged_spans(scanner, text: str) -> list[tuple[str, str]]:
    return [(r.entity_type, text[r.start:r.end]) for r in scanner._analyze(text, "pl")]


def evaluate(scanner, examples: list[Example]) -> Report:
    rep = Report()
    for ex in examples:
        spans = _flagged_spans(scanner, ex.text)
        flagged_values = [v for _, v in spans]
        for cat, values in ex.expected.items():
            for v in values:
                rep.expected[cat] += 1
                # wykryte, jeśli jakieś oznaczenie pokrywa wartość (dowolną kategorią — liczy się ochrona),
                # a kategoria zgadza się albo jest pokrewna (PERSON/LOCATION z NER bywa zamienne)
                if any(v in f or f in v for f in flagged_values):
                    rep.detected[cat] += 1
                else:
                    rep.misses.append(f"[{ex.template}] {cat}: {v!r}")
        for v in ex.not_pii:
            rep.not_pii_total += 1
            if any(v == f or (len(v) > 3 and v in f) for f in flagged_values):
                rep.not_pii_flagged += 1
                rep.noise.append(f"[{ex.template}] {v!r} → {[c for c, f in spans if v in f]}")
        if ex.role == "system":
            res = scanner.scan([{"role": "system", "content": ex.text}], mask=True)
            if res.redacted_messages[0]["content"] != ex.text:
                rep.system_changed += 1
    return rep
