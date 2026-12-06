"""Smoke-test policy grounding against the configured Vertex AI Search serving config.

Usage (Application Default Credentials):
    VERTEX_SEARCH_SERVING_CONFIG=projects/.../servingConfigs/default_search python -m scripts.probe_policy_search
"""

from __future__ import annotations

import asyncio
import sys

from app.config import get_settings
from app.grounding.policy_search import VertexAISearchPolicy

QUESTIONS = [
    "Can I take casual leave during the stock audit blackout?",
    "How many days after being sick can I apply for sick leave?",
    "Is 26 January a holiday?",
    "Probation lo earned leave vastunda?",
]


async def main() -> int:
    s = get_settings()
    if not s.vertex_search_serving_config:
        print("VERTEX_SEARCH_SERVING_CONFIG is not set", file=sys.stderr)
        return 2
    search = VertexAISearchPolicy(s.vertex_search_serving_config, s.vertex_search_location)
    ok = 0
    for q in QUESTIONS:
        ans = await search.search(q)
        if ans:
            ok += 1
            cites = ", ".join(c["title"] for c in ans.citations)
            print(f"Q: {q}\nA: {ans.answer}\n   [{cites}]\n")
        else:
            print(f"Q: {q}\nA: (no grounded answer)\n")
    print(f"{ok}/{len(QUESTIONS)} grounded")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
