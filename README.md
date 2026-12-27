# IdeaArena

A small CLI where multiple LLMs debate a hackathon idea and refine it to survive the preliminary round.

- **Builders (3)** improve user value, technical feasibility, and innovation/pitch.
- **Critics (3)** attack the current merged idea as a harsh rejecting judge, a technical-loophole skeptic, and a "this already exists" reviewer. They see only the current idea and context, never previous objections/history. Objections quoting absent text, mentioning unsupported numbers, or duplicating another objection (same or earlier round) are rejected before the moderator sees them.
- **A moderator** rules on every objection, updates the idea, and scores it against your judging criteria.
- **Numeric grounding is enforced in code**: generated text may only use numbers from user input or cited Scout results, with unit awareness (e.g. a criteria weight `30` does not authorize `30 minutes`). Unsupported numeric claims are removed from the merged idea and the round is penalized (`-5` per removed claim, capped at `-20`).
- **Contradiction checks** flag merged ideas that conflict with rules/users (e.g. shared record on localStorage without auth/server sync, English-only UI for Bangla/low-literacy users, extra hardware vs low-end phones) and add high-severity open issues (`-5` per contradiction, capped at `-15`).
- The loop runs up to 3 rounds, keeps the best-scoring idea version across rounds, and stops early when the score gain is under 5%.
- **Every round's idea is scored by the same independent judge** (the `fresh_judge` role/model, pinned after its first success) after unsupported claims are removed. Best-version selection and convergence use this independent score; the moderator's self-score is recorded only for comparison.
- A score drop is **not** treated as convergence: the next round restarts from the best version and gets a high-severity issue explaining what caused the drop.
- The best round's **fresh judge** output supplies the final score, verdict, judge Q&A, and remaining risks. Each Q&A answer must be defensible and include a concrete `evidence_to_collect` list, not just "no proof".
- Optional **Scout** uses Tavily to search for existing solutions (skipped with a warning if `TAVILY_KEYS` is not set).
- **OpenRouter is free-only**: only models ending in `:free` with zero prompt and completion price are allowed. If `config.yaml` resolves an OpenRouter role to a paid model, the run fails loudly instead of spending money.

Outputs land in `runs/<timestamp>/`: `final.md`, `debate.md`, `scores.json`.

## Requirements

- Python 3.11+
- LiteLLM, pydantic, python-dotenv, rich, PyYAML, httpx (pytest for tests)

## Setup

```bash
git clone https://github.com/Shri7ul/IdeaArena.git
cd IdeaArena
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then fill in keys
```

`.env` is gitignored. Never commit it. Keys are comma-separated (multiple keys per provider are rotated automatically):

```dotenv
OPENROUTER_KEYS=key1,key2
GROQ_KEYS=key1,key2,key3
GEMINI_KEYS=key1,key2,key3
TAVILY_KEYS=          # optional; Scout is skipped with a warning when empty
```

Keys are never printed, logged, or written to outputs; error messages and warnings are redacted.

## Usage

```bash
python main.py \
  --idea "CampusQueue: a QR-based virtual queue for university service desks that lets students join from their phone, see live wait estimates, and get notified near their turn." \
  --theme "Smart Campus / Student Life" \
  --rules "36-hour hackathon, teams up to 4, working demo required, no pre-built projects." \
  --criteria "Problem relevance 25%, Innovation 25%, Technical feasibility 20%, Working demo 20%, Pitch clarity 10%" \
  --skills "Python, FastAPI, React, basic ML" \
  --time-budget "36 hours" \
  --lang english
```

Options:

| Flag | Description |
|---|---|
| `--idea TEXT` | Idea to debate. May be empty; an ideator drafts one from the context. |
| `--idea-file PATH` | Read the idea from a file instead of `--idea`. |
| `--theme`, `--rules`, `--criteria`, `--skills`, `--time-budget` | Hackathon context. At least one of `--idea`, `--idea-file`, `--theme`, or `--criteria` is required. |
| `--lang english\|banglish` | Output language. `banglish` writes romanized Bengali (Latin script) in prompts/reports. |
| `--max-rounds 1\|2\|3` | Override `limits.max_rounds` from `config.yaml`. |
| `--config PATH` | Use a different `config.yaml`. |
| `--runs-dir DIR` | Output directory root (default `runs`). |

Examples:

```bash
# Empty idea: ideator drafts one from theme/criteria/skills/time budget
python main.py --theme "Climate resilience" --criteria "Impact 50%, Feasibility 50%" --skills "Python, React" --time-budget "24 hours"

# Banglish output
python main.py --idea-file idea.txt --theme "EdTech" --criteria "Impact, Novelty, Feasibility" --lang banglish
```

## How it works

1. **Live model discovery** — at startup the router fetches each provider's current model list (`/models` for OpenRouter and Groq, `v1beta/models` for Gemini). `config.yaml` maps each role to a provider plus ordered model preferences; these are resolved against the live list (exact matches first, then patterns), avoiding duplicate models across roles where possible. No guessed model IDs are used blindly. OpenRouter models are filtered to zero-priced `:free` entries; paid config picks raise a config error.
2. **Resilient router**
   - **429**: parses `retry-after` (header or message), cools that key down, and immediately falls back to the next key, then next model/provider. Cooled keys are not reused until their deadline passes. OpenRouter upstream model limits disable only that model; free daily quota exhaustion cools that key for the run.
   - **Timeouts / transient errors**: limited retries (2), then the next candidate model/provider.
   - **Model unavailable / insufficient credits**: tries the next key (availability can differ per account), then disables the model for the rest of the run if all keys fail.
   - **Invalid JSON / schema**: tolerant JSON extraction, repair prompt retries (`limits.max_json_retries`), then next candidate.
   - **Caps**: `max_tokens` per call (role-specific requests capped by `limits.max_tokens_per_call`) and `max_calls` per run (`limits.max_calls_per_run`).
   - **OpenRouter free models**: requests pass `reasoning.enabled=false` so reasoning models don't burn the whole token budget on hidden reasoning; models that require reasoning are skipped via fallback.
3. **Scout** — optional Tavily search for existing solutions; skipped with a warning if `TAVILY_KEYS` is empty or the search fails.
4. **Builders** — user value, technical feasibility, innovation & pitch. Each returns only its slice; the slices are merged into a candidate idea. Each sees only the current idea, open issues, context, and scout results.
5. **Critics** — harsh rejecting judge, technical loopholes, "this already exists". Each sees only the current merged candidate and context. Every objection includes `severity` (high/medium/low), `reason`, `fix`, and `target`; objections quoting absent text, using unsupported numbers, or near-duplicating another objection are filtered and recorded as `rejected_objections`.
6. **Moderator** — accepts or rejects every kept objection with a reason, marks whether the updated idea already resolves accepted objections, outputs the updated idea, and scores each criterion (0-100, weighted). Its text and idea are sanitized of unsupported numeric claims; removed claims are recorded and penalized.
7. **Grounding + contradictions** — the merged idea is sanitized of unsupported numeric claims, checked for contradictions with rules/users, and given open issues for any removals/contradictions.
8. **Independent judge** — the same `fresh_judge` role/model scores every round's sanitized idea against the criteria (seeing only that idea + criteria). Penalized independent score drives best-version selection, gains, and the stop rule.
9. **Loop** — repeats steps 4-8 for at most 3 rounds. Next round receives only the current idea and open issues (accepted but unresolved objections, plus code-detected unsupported-number/contradiction issues), never the full debate history. Stops early when the non-negative weighted score gain vs the previous best is below 5% (`limits.stop_gain_threshold`). If the score drops, that round is not convergence: the next round restarts from the best-scoring version and receives an extra `rN-score-drop` issue listing the criteria that dropped and the moderator rationale.
10. **Fresh judge output** — the best round's independent judge result provides per-criterion scores, verdict, summary, strengths/weaknesses, judge Q&A (defensible answer + `evidence_to_collect`, with `evidence_in_idea=false` flagged in `final.md`), and remaining risks.
11. **No invented facts** — prompts forbid fabricated facts, statistics, market sizes, competitor names, and citations; code enforces the numeric ban. Unverified claims are kept in `unverified_claims` and listed in `final.md`; suspected competitor risk is framed as unverified when Scout is skipped.

## Configuration (`config.yaml`)

- `limits`: token/call caps, timeouts, JSON retries, max rounds, stop-gain threshold, retry-after defaults.
- `providers`: env variable name (`key_env`), base URL, model-list URL, per-provider timeout.
- `roles`: `provider` + ordered `prefer` patterns for `ideator`, the 3 builders, the 3 critics, `moderator`, and `fresh_judge`.

The default config spreads roles across Groq, OpenRouter, and Gemini with distinct models for each builder, critic, moderator, and fresh judge. OpenRouter roles use only zero-priced `:free` models; if a `prefer` pattern resolves to a paid OpenRouter model the run raises `PaidModelError` before making calls. Adjust `prefer` lists to use different models; the router will fall back to other live models/providers automatically.

## Outputs

`runs/<timestamp>/`:

- **`final.md`** — title, one-liner, scores/verdict/penalty, Problem, Solution, USP, Target users, Architecture, Tech stack, MVP Scope, Pitch, Judge Q&A (answer + evidence to collect), Remaining risks, Unverified claims / assumptions, Contradiction check. Headings are localized for `--lang banglish`.
- **`debate.md`** — inputs, models used (and fallback notes), scout results/skip reason, per-round builder proposals, critic objections and filtered/rejected objections, moderator decisions, independent judge result, scores/penalties, score-drop notes, open issues, contradiction checks, removed numeric claims, stop reason, warnings.
- **`scores.json`** — structured machine-readable record: metadata, resolved/used models, scout results, per-round independent-judge/moderator scores, penalties, removed unsupported claims, contradictions, filtered objections, decisions, open issues, updated ideas, best final idea + `final_idea_round`, fresh judge output, safe call log, key-pool cooldown snapshot (no key values).

Committed real runs:

- `runs/20261227-032244/` — free-only `--lang banglish` run with an empty idea and live Scout (5 results). 3 rounds, 26 calls, all four OpenRouter roles served by `:free` models. Round 2 dropped from 78.25 to 77.75, so round 3 restarted from the best version and added `r2-score-drop`, improving to 82.5; fresh judge 77.8/100 "accept".
- `runs/20261226-003730/` — historical run from before the OpenRouter free-only restriction (2 rounds, 18 calls; it used paid OpenRouter models including `x-ai/grok-4.3`, which is why the restriction was added).

## Tests

All tests use mocked LLM/HTTP APIs (no network or real keys needed):

```bash
python -m pytest -q
```

Coverage includes: JSON extraction/repair and truncated-output rejection, 429 `retry-after` cooldown + key rotation, per-key/per-provider fallback, timeout retries, model-unavailable and insufficient-credit handling, OpenRouter free-only filtering and loud failure on paid config picks, OpenRouter reasoning-disable and daily-quota handling, call/token caps, live model discovery and role resolution, stop rule (below 5%, exact 5%, max 3 rounds), score-drop restart from the best version + best-idea retention, critic-only-current-idea prompt, absent-quote/unsupported-number/duplicate objection filtering, unit-aware numeric grounding and sanitization, scoring penalties, independent judge per round + model pinning + best selection, contradiction checks (shared record vs localStorage, English UI vs low-literacy users, hardware vs low-end phones, negated hardware mentions), judge Q&A defensible answer + evidence_to_collect schema/reporting, open-issue handoff without full history, fresh-judge isolation, moderator missing-decision handling, empty-idea ideation, scout skip/success/failure, banglish headings/instructions, output rendering, and key redaction.

## Notes / limitations

- LLM output quality varies; the moderator/fresh judge schemas are validated and retried, but a run can still fail if every candidate model is unreachable or over budget.
- Fresh judge Q&A is grounded only in the final idea; missing evidence is explicitly flagged rather than invented.
- Scout depends on a Tavily key; without it, novelty is flagged as unverified in prompts/reports.
- OpenRouter free models share upstream rate limits and a daily free-request quota per key; the router rotates keys and falls back to other providers, so a run may use fallback models even when primaries resolve to distinct `:free` models.
- `runs/` contains model-generated text and is committed for the example runs; remove old runs if you don't want them in git.
