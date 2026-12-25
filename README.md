# IdeaArena

A small CLI where multiple LLMs debate a hackathon idea and refine it to survive the preliminary round.

- **Builders (3)** improve user value, technical feasibility, and innovation/pitch.
- **Critics (3)** attack it as a harsh rejecting judge, a technical-loophole skeptic, and a "this already exists" reviewer.
- **A moderator** rules on every objection, updates the idea, and scores it against your judging criteria.
- The loop runs up to 3 rounds and stops early when the score gain is under 5%.
- A **fresh judge** sees only the final idea and criteria (no debate history) and returns a score, verdict, judge Q&A, and remaining risks.
- Optional **Scout** uses Tavily to search for existing solutions (skipped with a warning if `TAVILY_KEYS` is not set).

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

1. **Live model discovery** — at startup the router fetches each provider's current model list (`/models` for OpenRouter and Groq, `v1beta/models` for Gemini). `config.yaml` maps each role to a provider plus ordered model preferences; these are resolved against the live list (exact matches first, then patterns), avoiding duplicate models across roles where possible. No guessed model IDs are used blindly.
2. **Resilient router**
   - **429**: parses `retry-after` (header or message), cools that key down, and immediately falls back to the next key, then next model/provider. Cooled keys are not reused until their deadline passes.
   - **Timeouts / transient errors**: limited retries (2), then the next candidate model/provider.
   - **Model unavailable / insufficient credits**: tries the next key (availability can differ per account), then disables the model for the rest of the run if all keys fail.
   - **Invalid JSON / schema**: tolerant JSON extraction, repair prompt retries (`limits.max_json_retries`), then next candidate.
   - **Caps**: `max_tokens` per call (role-specific requests capped by `limits.max_tokens_per_call`) and `max_calls` per run (`limits.max_calls_per_run`).
3. **Scout** — optional Tavily search for existing solutions; skipped with a warning if `TAVILY_KEYS` is empty or the search fails.
4. **Builders** — user value, technical feasibility, innovation & pitch. Each returns only its slice; the slices are merged into a candidate idea. Each sees only the current idea, open issues, context, and scout results.
5. **Critics** — harsh rejecting judge, technical loopholes, "this already exists". Every objection includes `severity` (high/medium/low), `reason`, `fix`, and `target`.
6. **Moderator** — accepts or rejects every objection with a reason, marks whether the updated idea already resolves accepted objections, outputs the updated idea, and scores each criterion (0-100, weighted).
7. **Loop** — repeats steps 4-6 for at most 3 rounds. Next round receives only the current idea and open issues (accepted but unresolved objections), never the full debate history. Stops early when the weighted score gain vs the previous round is below 5% (`limits.stop_gain_threshold`).
8. **Fresh judge** — receives only the final idea and judging criteria. Returns per-criterion scores, verdict, summary, strengths/weaknesses, judge Q&A (answers with `evidence_in_idea=false` are flagged in `final.md`), and remaining risks.
9. **No invented facts** — prompts forbid fabricated facts, statistics, market sizes, competitor names, and citations. Unverified claims are kept in `unverified_claims` and listed in `final.md`; suspected competitor risk is framed as unverified when Scout is skipped.

## Configuration (`config.yaml`)

- `limits`: token/call caps, timeouts, JSON retries, max rounds, stop-gain threshold, retry-after defaults.
- `providers`: env variable name (`key_env`), base URL, model-list URL, per-provider timeout.
- `roles`: `provider` + ordered `prefer` patterns for `ideator`, the 3 builders, the 3 critics, `moderator`, and `fresh_judge`.

The default config spreads roles across Groq, OpenRouter, and Gemini with distinct models for each builder, critic, moderator, and fresh judge. Adjust `prefer` lists to use different models; the router will fall back to other live models/providers automatically.

## Outputs

`runs/<timestamp>/`:

- **`final.md`** — title, one-liner, scores/verdict, Problem, Solution, USP, Target users, Architecture, Tech stack, MVP Scope, Pitch, Judge Q&A, Remaining risks, Unverified claims / assumptions. Headings are localized for `--lang banglish`.
- **`debate.md`** — inputs, models used (and fallback notes), scout results/skip reason, per-round builder proposals, critic objections, moderator decisions, scores, open issues, stop reason, fresh judge summary, warnings.
- **`scores.json`** — structured machine-readable record: metadata, resolved/used models, scout results, per-round scores/gains/decisions/open issues/updated ideas, fresh judge output, final idea, safe call log, key-pool cooldown snapshot (no key values).

A committed real run is in `runs/20261226-003730/` (2 rounds, 18 calls, stop rule triggered on a negative gain; fresh judge 68.0/100 "borderline").

## Tests

All tests use mocked LLM/HTTP APIs (no network or real keys needed):

```bash
python -m pytest -q
```

Coverage includes: JSON extraction/repair and truncated-output rejection, 429 `retry-after` cooldown + key rotation, per-key/per-provider fallback, timeout retries, model-unavailable and insufficient-credit handling, call/token caps, live model discovery and role resolution, stop rule (below 5%, exact 5%, max 3 rounds), open-issue handoff without full history, fresh-judge isolation, moderator missing-decision handling, empty-idea ideation, scout skip/success/failure, banglish headings/instructions, output rendering, and key redaction.

## Notes / limitations

- LLM output quality varies; the moderator/fresh judge schemas are validated and retried, but a run can still fail if every candidate model is unreachable or over budget.
- Fresh judge Q&A is grounded only in the final idea; missing evidence is explicitly flagged rather than invented.
- Scout depends on a Tavily key; without it, novelty is flagged as unverified in prompts/reports.
- `runs/` contains model-generated text and is committed for the example run; remove old runs if you don't want them in git.
