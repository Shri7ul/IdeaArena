# IdeaArena — Plan

A small CLI where multiple LLMs debate a hackathon idea and refine it so it survives the preliminary round.

## Stack
- Python 3.11+, LiteLLM, pydantic, python-dotenv, rich, PyYAML, httpx, pytest.
- Keys from env/.env: `OPENROUTER_KEYS`, `GROQ_KEYS`, `GEMINI_KEYS` (comma-separated); optional `TAVILY_KEYS`. Never printed, logged, or committed.

## Layout
```
main.py                  CLI entry point
config.yaml              limits, providers, role -> provider + model preferences
ideaarena/
  config.py              config + env loading, key redaction helpers
  models.py              pydantic schemas (Idea, Objection, decisions, scores, ...)
  keys.py                key pool with per-key cooldown (retry-after aware)
  router.py              live model-list discovery, LiteLLM calls, fallback, JSON repair, call budget
  scout.py               Tavily search (skipped with warning when no key)
  pipeline.py            scout -> builders -> critics -> moderator -> rounds -> fresh judge
  report.py              runs/<timestamp>/{final.md, debate.md, scores.json}
tests/                   pytest suite with mocked APIs
```

## Router design
- Fetch each provider's live model list at startup (OpenRouter `/models`, Groq `/models`, Gemini `v1beta/models`).
- `config.yaml` maps each role to a provider and ordered model preferences (patterns); resolve against the live list, never guess an ID blindly. Models are assigned uniquely across roles where possible.
- Key pool: every key has a cooldown deadline. On 429 parse `retry-after` (header or message), cool that key, and immediately fall back to the next key, then next model/provider.
- Timeouts, connection errors, unavailable models, and invalid/invalid-schema JSON are retried a limited number of times, then fall back to the next candidate model/provider.
- Hard caps: `max_tokens` per call and `max_calls` per run (each provider attempt counts).
- JSON extraction tolerates code fences/prose; repair prompt retries on parse/validation errors.

## Pipeline
1. **Scout**: Tavily search for existing solutions; warn and skip if `TAVILY_KEYS` is missing.
2. **Builders (3, parallel-role, distinct models)**: user value, technical feasibility, innovation & pitch. Each returns only its slice; merged into the candidate idea.
3. **Critics (3, distinct models)**: harsh rejecting judge, technical loopholes, "this already exists". Each objection has `severity`, `reason`, `fix`.
4. **Moderator (distinct model)**: accept/reject every objection with a reason, set `resolved` flag, output updated idea + per-criterion scores.
5. **Loop** steps 2-4, max 3 rounds; stop early when score gain vs previous round is < 5%. Next round receives only the current idea and open issues (accepted, unresolved objections).
6. **Fresh judge (distinct model)**: sees only the final idea and judging criteria; returns scores, verdict, judge Q&A, remaining risks.

Prompts forbid invented facts/statistics; unverified claims are kept in `unverified_claims` and marked in the output.

## Inputs & output
- CLI flags: idea (optional/empty), theme, rules, criteria, skills, time budget, `--lang banglish|english`.
- Output: `runs/<timestamp>/final.md` (problem, solution, USP, architecture, MVP scope, judge Q&A, remaining risks), `debate.md`, `scores.json`.

## Quality
- Unit tests with mocked LiteLLM/HTTP: JSON parsing/repair, 429 cooldown + retry-after, key/provider fallback, timeout fallback, call/token caps, stop rule, open-issue handoff, fresh-judge isolation, scout skip, banglish headings, key redaction.
- One small real run, then README, small commits (secret-checked), push to main.
