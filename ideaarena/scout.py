"""Optional Tavily scout for existing solutions."""

from __future__ import annotations

from typing import Any, Callable

import httpx

from .config import Config, Redactor
from .models import ScoutItem, ScoutResult

TAVILY_URL = "https://api.tavily.com/search"


def run_scout(
    query_hint: str,
    theme: str,
    keys: list[str] | None,
    config: Config,
    http_post: Callable[..., Any] | None = None,
    redactor: Redactor | None = None,
) -> ScoutResult:
    clean_keys = [k.strip() for k in (keys or []) if k and k.strip()]
    redactor = redactor or Redactor(clean_keys)
    if not clean_keys:
        return ScoutResult(used=False, skipped_reason="TAVILY_KEYS not set; skipped existing-solution search.")

    query = " ".join(x for x in [(query_hint or "").strip(), (theme or "").strip()] if x)[:380]
    query = query or "hackathon idea"
    http_post = http_post or httpx.post
    errors: list[str] = []

    for key in clean_keys:
        payload = {
            "api_key": key,
            "query": query,
            "search_depth": "basic",
            "max_results": int(config.limits.max_scout_results),
        }
        try:
            resp = http_post(TAVILY_URL, json=payload, timeout=25.0)
        except Exception as exc:
            errors.append(redactor(f"{type(exc).__name__}: {exc}")[:160])
            continue
        status = getattr(resp, "status_code", 0)
        if status != 200:
            errors.append(f"HTTP {status}")
            continue
        try:
            data = resp.json()
        except Exception:
            errors.append("invalid JSON")
            continue
        items: list[ScoutItem] = []
        for r in (data.get("results") or [])[: int(config.limits.max_scout_results)]:
            if not isinstance(r, dict):
                continue
            items.append(
                ScoutItem(
                    title=str(r.get("title", ""))[:200],
                    url=str(r.get("url", ""))[:300],
                    snippet=str(r.get("content", ""))[:400],
                )
            )
        return ScoutResult(used=True, query=query, results=items)

    reason = redactor("Tavily search failed: " + "; ".join(errors[-2:]))[:240]
    return ScoutResult(used=False, skipped_reason=reason, query=query)
