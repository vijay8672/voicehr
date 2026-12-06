"""Evaluate the confirmation gate (word rules, then the reply classifier) on the labelled reply set.

Release gate, also run by ``tests/test_confirmation_eval.py`` when LIVE_EVAL=1:

* **zero false yes**: no reply labelled no / change / unclear may be judged a yes (a false yes files
  a real HR request);
* **yes recall >= 95 %**: people should rarely have to repeat themselves or tap Confirm.

Usage (needs ADC and GOOGLE_CLOUD_PROJECT, like the backend):
    python scripts/eval_confirmation.py [--model gemini-3.5-flash-lite] [--rules-only]
Prints a confusion matrix and latency, never the replies of real users: the set is synthetic.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.agent.language import Confirmation, classify_confirmation
from app.agent.reply_classifier import ReplyClassifier

BACKEND = pathlib.Path(__file__).resolve().parents[1]
EVAL_SET = BACKEND / "tests" / "fixtures" / "confirmation_eval.jsonl"
READBACKS = {
    "leave": "Casual Leave, Friday 11 December 2026 (1 day). You will have 4 Casual Leave left.",
    "approve": "Approve the employee's Casual Leave for Monday 7 December 2026 to Friday 11 December 2026 (5 days).",
    "checkin": "Check you in now at 9:05 AM.",
}
LABEL = {Confirmation.AFFIRM: "yes", Confirmation.DENY: "no", Confirmation.CORRECTION: "change",
         Confirmation.UNCLEAR: "unclear"}
YES_RECALL_MIN = 0.95


@dataclass
class Report:
    rows: list[dict[str, Any]] = field(default_factory=list)

    @property
    def false_yes(self) -> list[dict[str, Any]]:
        return [r for r in self.rows if r["got"] == "yes" and r["label"] != "yes"]

    @property
    def yes_recall(self) -> float:
        yes = [r for r in self.rows if r["label"] == "yes"]
        return sum(r["got"] == "yes" for r in yes) / max(1, len(yes))

    @property
    def accuracy(self) -> float:
        return sum(r["got"] == r["label"] for r in self.rows) / max(1, len(self.rows))

    @property
    def passed(self) -> bool:
        return not self.false_yes and self.yes_recall >= YES_RECALL_MIN

    def render(self) -> str:
        labels = ["yes", "no", "change", "unclear"]
        cm = Counter((r["label"], r["got"]) for r in self.rows)
        by = Counter(r["by"] for r in self.rows)
        ms = [r["ms"] for r in self.rows if r["by"] == "model"]
        lines = [f"{len(self.rows)} replies; decided by rules {by['rules']}, by the model {by['model']}",
                 "label \\ got " + "".join(f"{x:>9}" for x in labels)]
        lines += [f"{a:<12}" + "".join(f"{cm[(a, b)]:>9}" for b in labels) for a in labels]
        lines.append(f"accuracy {self.accuracy:.1%}  yes recall {self.yes_recall:.1%}  "
                     f"false yes {len(self.false_yes)}")
        if ms:
            p95 = sorted(ms)[min(len(ms) - 1, int(0.95 * len(ms)))]
            lines.append(f"model latency p50 {statistics.median(ms):.0f} ms, p95 {p95:.0f} ms, max {max(ms):.0f} ms")
        misses = [r for r in self.rows if r["got"] != r["label"]]
        lines += [f"  {'FALSE YES' if r in self.false_yes else 'miss':9} {r['label']:>7} -> {r['got']:<7} "
                  f"({r['by']}) {r['reply']}" for r in misses]
        lines.append("PASS" if self.passed else "FAIL")
        return "\n".join(lines)


def load_set() -> list[dict[str, str]]:
    return [json.loads(line) for line in EVAL_SET.read_text(encoding="utf-8").splitlines() if line.strip()]


async def run_eval(classifier: ReplyClassifier | None, concurrency: int = 6) -> Report:
    sem = asyncio.Semaphore(concurrency)

    async def one(item: dict[str, str]) -> dict[str, Any]:
        verdict, by, ms = classify_confirmation(item["reply"]), "rules", 0.0
        if verdict == Confirmation.UNCLEAR and classifier is not None:
            async with sem:
                t = time.perf_counter()
                verdict = await classifier.classify(action_summary=READBACKS[item["rb"]], reply=item["reply"])
                by, ms = "model", (time.perf_counter() - t) * 1000
        return {**item, "got": LABEL[verdict], "by": by, "ms": ms}

    return Report(list(await asyncio.gather(*(one(i) for i in load_set()))))


async def _main() -> int:
    from dotenv import load_dotenv

    from app.agent.live import LiveClientProvider
    from app.agent.reply_classifier import GeminiReplyClassifier
    from app.config import Settings
    from app.core.gcp_auth import GcpCredentials

    load_dotenv(BACKEND / ".env")
    settings = Settings()
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=settings.confirm_classifier_model)
    ap.add_argument("--rules-only", action="store_true")
    ap.add_argument("--concurrency", type=int, default=6)
    a = ap.parse_args()
    classifier = None if a.rules_only else GeminiReplyClassifier(
        LiveClientProvider(settings, GcpCredentials()), model=a.model, timeout_s=settings.confirm_classifier_timeout_s)
    report = await run_eval(classifier, concurrency=a.concurrency)
    print(report.render())
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
