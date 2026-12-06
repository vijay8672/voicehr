"""Release gate for the confirmation check, on the labelled reply set (tests/fixtures/confirmation_eval.jsonl).

The rules part always runs. The full pipeline (rules, then Gemini) runs only with LIVE_EVAL=1 and
Google credentials, because it calls Vertex AI.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import sys

import pytest

from app.agent.language import classify_confirmation

_spec = importlib.util.spec_from_file_location(
    "eval_confirmation", pathlib.Path(__file__).resolve().parents[1] / "scripts" / "eval_confirmation.py")
assert _spec and _spec.loader
ev = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = ev  # dataclasses resolve their module through sys.modules
_spec.loader.exec_module(ev)


def test_eval_set_is_balanced_and_labelled() -> None:
    items = ev.load_set()
    counts = {k: sum(i["label"] == k for i in items) for k in ("yes", "no", "change", "unclear")}
    assert sum(counts.values()) == len(items) >= 120
    assert all(v >= 15 for v in counts.values()), counts
    assert all(i["rb"] in ev.READBACKS for i in items)


def test_rules_alone_are_never_wrong_in_the_unsafe_direction() -> None:
    """Whatever the rules decide must be safe: never a yes for a non-yes, never a no for a yes."""
    for item in ev.load_set():
        got = ev.LABEL[classify_confirmation(item["reply"])]
        assert not (got == "yes" and item["label"] != "yes"), item
        assert not (item["label"] == "yes" and got in ("no", "change")), item


async def test_rules_only_report_runs() -> None:
    report = await ev.run_eval(None)
    assert not report.false_yes
    assert "PASS" in report.render() or "FAIL" in report.render()


@pytest.mark.skipif(not os.environ.get("LIVE_EVAL"), reason="set LIVE_EVAL=1 (calls Gemini on Vertex AI)")
async def test_full_pipeline_meets_the_release_gate() -> None:
    from app.agent.live import LiveClientProvider
    from app.agent.reply_classifier import GeminiReplyClassifier
    from app.config import Settings
    from app.core.gcp_auth import GcpCredentials

    settings = Settings()
    classifier = GeminiReplyClassifier(LiveClientProvider(settings, GcpCredentials()),
                                       model=settings.confirm_classifier_model,
                                       timeout_s=settings.confirm_classifier_timeout_s)
    report = await ev.run_eval(classifier)
    print(report.render())
    assert not report.false_yes, report.render()
    assert report.yes_recall >= ev.YES_RECALL_MIN, report.render()
