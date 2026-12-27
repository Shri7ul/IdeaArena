"""Unit tests for deterministic grounding, sanitization, dedupe, and contradiction checks."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ideaarena.models import CriterionScore, FreshJudgeOutput, Idea, JudgeQA, Objection, RunInput, ScoutItem, ScoutResult
from ideaarena.prompts import fresh_judge_messages
from ideaarena.report import render_final_md
from ideaarena.validation import (
    allowed_claims,
    detect_contradictions,
    is_near_duplicate,
    objection_allowed_claims,
    objection_rejection_reason,
    sanitize_idea,
    sanitize_judge_output,
    sanitize_text,
    unsupported_numbers,
)


def _demo_input() -> RunInput:
    return RunInput(
        idea=(
            "A Bangla SMS/app system for rickshaw garages and drivers to log daily rent and payments, "
            "so both sides have the same record and disputes drop."
        ),
        theme="Tech for the informal economy in Bangladesh",
        rules="3-member student team, working prototype required, must be usable on low-end phones",
        criteria="problem relevance 30, innovation 20, feasibility 25, impact 15, presentation 10",
        skills="Python, web, basic ML, ESP32",
        time_budget="2 weeks",
        lang="banglish",
    )


def test_numeric_claims_are_unit_aware_and_ignore_identifiers():
    allowed = allowed_claims(_demo_input())
    text = (
        "E system diye garage owner ra 100% rent record retention pabe, ar dispute time "
        "30 minute theke 5 minute e kome jabe. 2-week MVP for 3-member team with ESP32 and R1 label."
    )
    assert unsupported_numbers(text, allowed) == ["100%", "30 minute", "5 minute"]
    assert unsupported_numbers("Talk to 5-10 jon drivers for 2-3 din", allowed) == [
        "5 count",
        "10 count",
        "2 day",
        "3 day",
    ]
    # 2 weeks, 3 members, ESP32, and R1 are grounded/identifiers, not violations.
    clean, removed = sanitize_text(text, allowed, "value_proposition")
    assert "100%" not in clean and "30 minute" not in clean and "5 minute" not in clean
    assert "2-week MVP for 3-member team with ESP32 and R1 label." in clean
    assert len(removed) == 2


def test_scout_sources_are_allowed_but_units_still_must_match():
    inp = _demo_input()
    scout = ScoutResult(
        used=True,
        results=[ScoutItem(title="Study", url="https://example.test/a", snippet="A pilot reached 5 users")],
    )
    allowed = allowed_claims(inp, scout)
    assert unsupported_numbers("The pilot reached 5 users.", allowed) == []
    assert unsupported_numbers("The system cuts disputes by 5 minutes.", allowed) == ["5 minute"]


def test_sanitize_idea_removes_unsupported_numeric_claims_and_preserves_safe_text():
    inp = _demo_input()
    allowed = allowed_claims(inp)
    idea = Idea(
        title="RickshawBaki Ledger",
        problem="Manual khata loses records; 70% disputes happen daily.",
        solution="Garage owner and driver log rent in a shared ledger.",
        value_proposition="100% rent record retention, and dispute time drops from 30 minute to 5 minute.",
        target_users=["Rickshaw garage owner (30-50 bochor boyos)", "Rickshaw driver"],
        architecture="Python backend with SQLite and Bangla UI.",
        mvp_scope=["Bangla UI for garage owner", "100% digital record retention"],
        tech_stack=["Python", "SQLite", "localStorage"],
        risks=["2-week timeline is tight"],
        unverified_claims=["70% disputes happen daily"],
    )
    clean, removed = sanitize_idea(idea, allowed)
    blob = clean.model_dump_json()
    for bad in ("70%", "100%", "30 minute", "5 minute", "30-50"):
        assert bad not in blob
    assert clean.problem == "Manual khata loses records."
    assert clean.value_proposition == ""
    assert clean.target_users == ["Rickshaw garage owner", "Rickshaw driver"]
    assert clean.mvp_scope == ["Bangla UI for garage owner"]
    assert clean.risks == ["2-week timeline is tight"]
    removed_numbers = {n for claim in removed for n in claim["numbers"]}
    assert {"70%", "100%", "30 minute", "5 minute"} <= removed_numbers


def test_absent_quoted_text_and_unsupported_numbers_reject_objections():
    inp = _demo_input()
    allowed = allowed_claims(inp)
    idea = Idea(
        title="RickshawBaki Ledger",
        problem="Garage owners and drivers use a paper khata for daily rent.",
        solution="A Bangla low-end phone web ledger.",
        usp="Offline-first shared ledger.",
    )

    absent_quote = Objection(
        severity="high",
        reason="The idea claims 'dispute reduction 70%' without proof.",
        fix="Remove the figure.",
        target="problem",
    )
    assert "quotes text absent from current idea" in objection_rejection_reason(absent_quote, idea, allowed)

    unsupported_number = Objection(
        severity="high",
        reason="The idea needs 70% fewer disputes to be viable.",
        fix="Validate demand.",
        target="problem",
    )
    assert "unsupported number" in objection_rejection_reason(unsupported_number, idea, allowed)

    present_quote = Objection(
        severity="medium",
        reason="The claim 'paper khata' is not tied to a specific garage workflow.",
        fix="Add the daily workflow.",
        target="problem",
    )
    assert objection_rejection_reason(present_quote, idea, allowed) == ""

    # A quote from a provided Scout result/rules context is allowed; the original user idea is not.
    scout_quote = Objection(
        severity="medium",
        reason="Scout result 'Millions of Shopkeepers Using TallyKhata' shows an existing ledger app.",
        fix="Explain the difference.",
        target="usp",
    )
    assert "quotes text absent from current idea" in objection_rejection_reason(
        scout_quote, idea, allowed
    )
    assert objection_rejection_reason(
        scout_quote, idea, allowed, extra_text="Scout result 'Millions of Shopkeepers Using TallyKhata'"
    ) == ""


def test_objections_allow_criteria_percent_and_fix_numbers_but_ban_reason_numbers():
    inp = _demo_input()
    allowed = objection_allowed_claims(inp)
    idea = Idea(
        title="RickshawBaki Ledger",
        problem="Garage owners and drivers use a paper khata for daily rent and payment records.",
        solution="A Bangla low-end phone web ledger.",
    )

    criteria_weight = Objection(
        severity="high",
        reason="Problem relevance 30% is weak; the problem statement is generic.",
        fix="Add one concrete dispute scenario from a garage.",
        target="problem",
    )
    assert objection_rejection_reason(criteria_weight, idea, allowed) == ""

    fix_number = Objection(
        severity="medium",
        reason="The pitch is generic and does not show a demo.",
        fix="Record a 2-minute video of the daily rent entry flow.",
        target="pitch",
    )
    assert objection_rejection_reason(fix_number, idea, allowed) == ""

    reason_number = Objection(
        severity="high",
        reason="Adoption must reach 70% for the idea to be viable.",
        fix="Validate demand.",
        target="problem",
    )
    assert "unsupported number" in objection_rejection_reason(reason_number, idea, allowed)

    target_number = Objection(
        severity="medium",
        reason="The workflow is unclear.",
        fix="Add steps.",
        target="problem 70%",
    )
    assert "unsupported number" in objection_rejection_reason(target_number, idea, allowed)

    # Criteria percentages are allowed only for objections, not for generated idea text.
    assert unsupported_numbers("Problem relevance 30% is weak.", allowed_claims(inp)) == ["30%"]


def test_quote_matching_accepts_close_paraphrases_but_rejects_stale_claims():
    inp = _demo_input()
    allowed = objection_allowed_claims(inp)
    idea = Idea(
        title="RickshawBaki Ledger",
        problem="Garage owners and drivers use a paper khata for daily rent and payment records.",
        solution="A web dashboard designed for low-end phones with Bangla labels.",
        usp="Lightweight design for low-end phones.",
    )

    paraphrase_problem = Objection(
        severity="medium",
        reason="The 'daily rent record' is not tied to a concrete garage workflow.",
        fix="Describe the daily entry flow.",
        target="problem",
    )
    assert objection_rejection_reason(paraphrase_problem, idea, allowed) == ""

    paraphrase_usp = Objection(
        severity="medium",
        reason="'lightweight low-end phone' does not differentiate the idea from TallyKhata.",
        fix="Name the unique mechanism.",
        target="usp",
    )
    assert objection_rejection_reason(paraphrase_usp, idea, allowed) == ""

    stale_claim = Objection(
        severity="high",
        reason="The idea claims 'dispute reduction 70%' without proof.",
        fix="Remove the figure.",
        target="problem",
    )
    assert "quotes text absent" in objection_rejection_reason(stale_claim, idea, allowed)

    stale_text = Objection(
        severity="high",
        reason="The idea relies on 'blockchain smart contract escrow' for trust.",
        fix="Explain the mechanism.",
        target="solution",
    )
    assert "quotes text absent" in objection_rejection_reason(stale_text, idea, allowed)

    stale_short = Objection(
        severity="medium",
        reason="The idea says there is 'no reliable system' today.",
        fix="Name the current process.",
        target="problem",
    )
    assert "quotes text absent" in objection_rejection_reason(stale_short, idea, allowed)


def test_near_duplicate_detection_catches_repeated_but_not_distinct_objections():
    a = (
        "Problem relevance 30% criteria not met: The problem statement is generic and copied from "
        "existing solutions like TallyKhata and Amar Auto without specific insight into rickshaw sector "
        "pain points. Claiming 'dispute reduction 70%' is an unverified assumption."
    )
    b = (
        "Problem relevance 30%: Idea copies generic manual record issues from TallyKhata/Amar Auto "
        "without specific rickshaw sector pain points. Claiming 'dispute reduction 70%' is an unverified "
        "assumption, not verified problem depth for informal transport."
    )
    c = "Pitch does not name the first pilot user or the demo scenario."
    assert is_near_duplicate(a, b) is True
    assert is_near_duplicate(a, c) is False


def test_contradictions_detect_shared_localstorage_and_english_ui():
    inp = _demo_input()
    idea = Idea(
        title="RickshawBaki Ledger",
        problem="Rickshaw garage owners and drivers dispute daily rent.",
        solution="Garage owner and driver share one ledger stored in localStorage.",
        usp="Shared record for both sides.",
        target_users=["Rickshaw garage owner", "Rickshaw driver"],
        architecture="Offline-first PWA using localStorage only; no backend required.",
        mvp_scope=["English UI for garage owner and driver", "Shared ledger view using localStorage"],
        tech_stack=["HTML", "JavaScript", "localStorage"],
    )
    keys = {c["key"] for c in detect_contradictions(idea, inp)}
    assert "shared-record-localstorage" in keys
    assert "english-ui-low-literacy" in keys

    fixed = idea.model_copy(
        update={
            "solution": "Garage owner and driver log in with a PIN to a shared server-side ledger synced offline.",
            "architecture": "Python Flask API with SQLite as the source of truth and offline sync.",
            "mvp_scope": ["Bangla icon-first UI for garage owner and driver", "Offline rent entry synced to the server"],
            "tech_stack": ["Python", "Flask", "SQLite", "HTML", "JavaScript"],
        }
    )
    assert detect_contradictions(fixed, inp) == []


def test_negated_hardware_mention_is_not_flagged_but_real_hardware_is():
    inp = _demo_input()
    base = Idea(
        title="RickshawKhata",
        problem="Rickshaw garage owners and drivers dispute daily rent.",
        solution="Bangla SMS and web app with server sync for garage owners and drivers.",
        target_users=["Rickshaw garage owner", "Rickshaw driver"],
        architecture=(
            "Python backend with SQLite and Bangla UI. ESP32 is not used in the MVP because it adds "
            "hardware complexity that cannot be reliably built and demoed within two weeks."
        ),
        mvp_scope=["Bangla SMS payment confirmation", "Web dashboard for garage owners"],
        tech_stack=["Python", "Flask", "SQLite"],
    )
    assert detect_contradictions(base, inp) == []

    positive = base.model_copy(
        update={"mvp_scope": ["Bangla SMS payment confirmation", "ESP32 RFID reader integration"]}
    )
    assert "hardware-vs-low-end-phones" in {c["key"] for c in detect_contradictions(positive, inp)}


def test_judge_narrative_is_sanitized_of_unsupported_numbers_without_changing_scores():
    inp = _demo_input()
    allowed = allowed_claims(inp)
    fresh = FreshJudgeOutput(
        criteria_scores=[CriterionScore(criterion="Impact", score=70, weight=30)],
        verdict="borderline",
        summary="The idea could cut disputes by 100% if adopted.",
        judge_qa=[
            {
                "question": "How will you validate adoption?",
                "answer": "Run a pilot with 5-10 drivers and collect feedback.",
                "evidence_in_idea": False,
                "evidence_to_collect": ["Interview 5-10 drivers", "Collect pilot feedback notes"],
            }
        ],
        remaining_risks=["100% retention is assumed"],
    )
    clean, removed = sanitize_judge_output(fresh, allowed)
    blob = clean.model_dump_json()
    assert "100%" not in blob and "5-10" not in blob
    assert clean.criteria_scores[0].score == 70  # scores are not altered
    assert clean.judge_qa[0].evidence_to_collect == ["Collect pilot feedback notes"]
    assert "does not provide direct evidence" in clean.judge_qa[0].answer
    assert removed


def test_judge_qa_requires_defensible_answer_and_evidence_to_collect():
    with pytest.raises(ValidationError):
        JudgeQA(question="Why will users adopt it?", answer="No proof.", evidence_in_idea=False, evidence_to_collect=["interviews"])
    with pytest.raises(ValidationError):
        JudgeQA(
            question="Why will users adopt it?",
            answer="The idea addresses a concrete daily workflow and should be validated with users.",
            evidence_in_idea=False,
            evidence_to_collect=[],
        )
    qa = JudgeQA(
        question="Why will users adopt it?",
        answer="The idea addresses a concrete daily workflow and should be validated with a small pilot.",
        evidence_in_idea=False,
        evidence_to_collect=["pilot usage logs", "interview notes from garage owners"],
    )
    assert qa.evidence_to_collect == ["pilot usage logs", "interview notes from garage owners"]


def test_judge_prompt_and_final_report_show_evidence_to_collect():
    inp = _demo_input()
    system = fresh_judge_messages(Idea(title="T", problem="P"), inp)[0]["content"]
    assert "defensible" in system
    assert "evidence_to_collect" in system

    payload = {
        "input": {"lang": "english"},
        "final_idea": Idea(title="T", problem="P", solution="S", usp="U").model_dump(),
        "fresh_judge": {
            "verdict": "accept",
            "judge_qa": [
                {
                    "question": "What is your traction?",
                    "answer": "The idea is a prototype; validate it with a small pilot before claiming adoption.",
                    "evidence_in_idea": False,
                    "evidence_to_collect": ["pilot usage logs", "interview notes from garage owners"],
                }
            ],
            "remaining_risks": ["R1"],
        },
        "fresh_judge_score": 80.0,
        "moderator_score": 75.0,
        "final_contradictions": [],
    }
    md = render_final_md(payload)
    assert "The idea is a prototype; validate it with a small pilot" in md
    assert "Evidence to collect" in md
    assert "pilot usage logs" in md and "interview notes from garage owners" in md
    assert "Not evidenced in the idea" in md
