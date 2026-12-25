"""Command line interface for IdeaArena."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv
from rich.console import Console

from .config import Config, Redactor, load_config, load_keys, load_tavily_keys
from .keys import KeyPool
from .models import RunInput
from .pipeline import run_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ideaarena",
        description="Multiple LLMs debate a hackathon idea and refine it to survive the preliminary round.",
    )
    parser.add_argument("--idea", default="", help="Hackathon idea text. May be empty (an ideator drafts one).")
    parser.add_argument("--idea-file", default="", help="Read the idea text from a file instead of --idea.")
    parser.add_argument("--theme", default="", help="Hackathon theme / track.")
    parser.add_argument("--rules", default="", help="Hackathon rules and constraints.")
    parser.add_argument("--criteria", default="", help="Judging criteria (names and/or weights).")
    parser.add_argument("--skills", default="", help="Team skills (what the team can build).")
    parser.add_argument("--time-budget", default="", help="Time budget, e.g. '36 hours'.")
    parser.add_argument(
        "--lang",
        choices=["english", "banglish"],
        default="english",
        help="Language for generated text: english or banglish (romanized Bengali).",
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        choices=[1, 2, 3],
        default=None,
        help="Override max debate rounds (1-3; default from config.yaml).",
    )
    parser.add_argument("--config", default=None, help="Path to config.yaml (default: project config.yaml).")
    parser.add_argument("--runs-dir", default="runs", help="Directory where runs/<timestamp>/ is written.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    load_dotenv(override=False)
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console()

    idea = args.idea or ""
    if args.idea_file:
        try:
            idea = Path(args.idea_file).read_text(encoding="utf-8")
        except OSError as exc:
            console.print(f"[red]Could not read --idea-file:[/red] {exc}")
            return 2

    if not any([idea.strip(), args.theme.strip(), args.criteria.strip()]):
        console.print(
            "[red]Provide at least one of --idea, --idea-file, --theme, or --criteria.[/red]",
            markup=True,
        )
        return 2

    try:
        config: Config = load_config(args.config)
    except Exception as exc:
        console.print(f"[red]Could not load config:[/red] {exc}")
        return 2

    if args.max_rounds is not None:
        config.limits.max_rounds = args.max_rounds

    keys = load_keys(config)
    tavily_keys = load_tavily_keys()
    pool = KeyPool(keys)
    redactor = Redactor(pool.all_values() + tavily_keys)

    if not any(pool.has_keys(p) for p in config.providers):
        console.print(
            "[red]No API keys found.[/red] Set OPENROUTER_KEYS, GROQ_KEYS, and/or GEMINI_KEYS in .env "
            "(see .env.example).",
            markup=True,
        )
        return 2

    inp = RunInput(
        idea=idea,
        theme=args.theme,
        rules=args.rules,
        criteria=args.criteria,
        skills=args.skills,
        time_budget=args.time_budget,
        lang=args.lang,
    )

    try:
        result = run_pipeline(
            inp,
            config,
            pool,
            runs_dir=args.runs_dir,
            tavily_keys=tavily_keys,
            notify=lambda msg: console.print(redactor(msg), markup=False),
        )
    except Exception as exc:
        console.print(f"[red]Run failed:[/red] {redactor(f'{type(exc).__name__}: {exc}')}", markup=True)
        return 1

    console.print(
        f"[green]Done.[/green] Final score {result.final_score:.1f}/100 "
        f"(moderator {result.moderator_score:.1f}/100), {result.rounds_run} round(s), "
        f"{result.calls_used} call(s).",
        markup=True,
    )
    console.print(f"final.md:  {result.final_path}", markup=False)
    console.print(f"debate.md: {result.debate_path}", markup=False)
    console.print(f"scores.json: {result.scores_path}", markup=False)
    return 0
