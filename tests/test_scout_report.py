"""Scout, report, CLI parser, and score helper tests."""

from __future__ import annotations

import json

from conftest import FakeClock, FakeResponse, make_router_config
from ideaarena.cli import build_parser
from ideaarena.config import Redactor
from ideaarena.keys import KeyPool
from ideaarena.models import (
    CriterionScore,
    Idea,
    ScoutItem,
    ScoutResult,
    apply_criteria_weights,
    overall_score,
    parse_criteria_weights,
)
from ideaarena.report import labels_for, render_final_md
from ideaarena.scout import run_scout


def _scout_config():
    return make_router_config()


def test_scout_skips_without_keys():
    res = run_scout("idea", "theme", [], _scout_config())
    assert res.used is False
    assert "TAVILY_KEYS" in res.skipped_reason
    assert res.results == []


def test_scout_uses_first_working_key_and_parses_results():
    calls = []

    def fake_post(url, json=None, timeout=None):
        calls.append(json)
        if json["api_key"] == "t1":
            return FakeResponse(429, {})
        return FakeResponse(
            200,
            {
                "results": [
                    {"title": "App One", "url": "https://one.example", "content": "x" * 600},
                    {"title": "App Two", "url": "https://two.example", "content": "short"},
                ]
            },
        )

    res = run_scout("study planner", "education", ["t1", "t2"], _scout_config(), http_post=fake_post)
    assert res.used is True
    assert [c["api_key"] for c in calls] == ["t1", "t2"]
    assert calls[0]["query"] == "study planner education"
    assert calls[0]["max_results"] == 3
    assert [r.title for r in res.results] == ["App One", "App Two"]
    assert len(res.results[0].snippet) == 400  # truncated


def test_scout_failure_redacts_key():
    def fake_post(url, json=None, timeout=None):
        raise RuntimeError(f"boom {json['api_key']}")

    res = run_scout("idea", "theme", ["tvly-secretvalue123"], _scout_config(), http_post=fake_post)
    assert res.used is False
    assert "Tavily search failed" in res.skipped_reason
    assert "tvly-secretvalue123" not in res.skipped_reason


def test_key_pool_snapshot_hides_values_and_expires_cooldown():
    clock = FakeClock(100.0)
    pool = KeyPool({"groq": ["secret-key-value", "other-secret"]}, clock=clock)
    assert pool.has_keys("groq") is True
    assert pool.has_keys("missing") is False

    key = pool.next_available("groq")
    assert key is not None and key.index == 0
    pool.mark_cooldown(key, 15)
    snap = pool.snapshot()
    assert "secret-key-value" not in json.dumps(snap)
    assert snap["groq"][0]["cooldown_remaining"] == 15.0
    assert snap["groq"][0]["available"] is False
    assert pool.next_available("groq").index == 1
    clock.advance(15)
    assert pool.snapshot()["groq"][0]["available"] is True
    assert pool.earliest_available_in() == 0.0
    assert "secret-key-value" not in repr(key)


def test_idea_coerces_dict_architecture_without_python_list_repr():
    idea = Idea(architecture={"overview": "client-server", "components": ["React", "FastAPI"]})
    assert "overview: client-server" in idea.architecture
    assert "React; FastAPI" in idea.architecture
    assert "['React'" not in idea.architecture


def test_overall_score_weighted_and_unweighted():
    scores = [
        CriterionScore(criterion="Impact", score=80, weight=2),
        CriterionScore(criterion="Feasibility", score=50, weight=1),
    ]
    assert overall_score(scores) == 70.0
    assert overall_score([CriterionScore(criterion="A", score=60), CriterionScore(criterion="B", score=80)]) == 70.0
    assert overall_score([]) == 0.0


def test_criteria_weights_from_criteria_text_ignore_model_weights():
    weights = parse_criteria_weights(
        "problem relevance 30, innovation 20, feasibility 25, impact 15, presentation 10"
    )
    assert weights == [
        ("problem relevance", 30.0),
        ("innovation", 20.0),
        ("feasibility", 25.0),
        ("impact", 15.0),
        ("presentation", 10.0),
    ]
    assert parse_criteria_weights("Impact 40%, Feasibility 60%") == [
        ("impact", 40.0),
        ("feasibility", 60.0),
    ]

    scores = [
        CriterionScore(criterion="problem_relevance", score=78, weight=1.0),
        CriterionScore(criterion="Innovation", score=65, weight=1.0),
        CriterionScore(criterion="feasibility", score=72, weight=1.0),
        CriterionScore(criterion="Impact", score=70, weight=1.0),
        CriterionScore(criterion="Presentation", score=68, weight=1.0),
    ]
    adjusted, total = apply_criteria_weights(scores, weights)
    assert total == 71.7
    assert [c.weight for c in adjusted] == [30.0, 20.0, 25.0, 15.0, 10.0]

    # Model weights are ignored even when names do not match the criteria (plain mean fallback).
    _, unmatched = apply_criteria_weights(
        [
            CriterionScore(criterion="A", score=60, weight=9),
            CriterionScore(criterion="B", score=80, weight=1),
        ],
        parse_criteria_weights("Impact 40%, Feasibility 60%"),
    )
    assert unmatched == 70.0


def test_cli_parser_defaults_and_options():
    parser = build_parser()
    args = parser.parse_args(
        [
            "--idea",
            "my idea",
            "--theme",
            "edu",
            "--rules",
            "48h",
            "--criteria",
            "Impact",
            "--skills",
            "python",
            "--time-budget",
            "36h",
            "--lang",
            "banglish",
            "--max-rounds",
            "2",
        ]
    )
    assert args.lang == "banglish"
    assert args.max_rounds == 2
    assert args.idea == "my idea"
    assert args.runs_dir == "runs"

    defaults = parser.parse_args([])
    assert defaults.lang == "english"
    assert defaults.max_rounds is None


def test_final_md_handles_missing_fields_and_empty_judge():
    payload = {
        "input": {"lang": "english"},
        "final_idea": Idea(title="T", problem="P").model_dump(),
        "fresh_judge": {"verdict": "borderline", "judge_qa": [], "remaining_risks": []},
        "fresh_judge_score": 42.0,
        "moderator_score": 40.0,
    }
    md = render_final_md(payload)
    assert md.startswith("# T")
    assert "Not specified." in md
    assert "No judge questions were generated." in md
    assert "## Remaining risks" in md
    assert labels_for("banglish")["problem"] == "Problem (Somossa)"
    assert labels_for("unknown")["problem"] == "Problem"


def test_render_final_md_marks_unevidenced_qa():
    payload = {
        "input": {"lang": "english"},
        "final_idea": Idea(title="T", problem="P", solution="S", usp="U").model_dump(),
        "fresh_judge": {
            "verdict": "accept",
            "judge_qa": [
                {"question": "Q1?", "answer": "A1", "evidence_in_idea": True},
                {"question": "Q2?", "answer": "Missing", "evidence_in_idea": False},
            ],
            "remaining_risks": ["R1"],
        },
        "fresh_judge_score": 80.0,
        "moderator_score": 75.0,
    }
    md = render_final_md(payload)
    assert "### Q1: Q1?" in md and "### Q2: Q2?" in md
    assert "Not evidenced in the idea" in md
    assert "Q1?" in md
