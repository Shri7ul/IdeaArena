"""Prompt builders. Every prompt asks for strict JSON and forbids invented facts."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel

from .models import (
    CriticOutput,
    FeasibilityOutput,
    FreshJudgeOutput,
    Idea,
    InnovationOutput,
    ModeratorOutput,
    OpenIssue,
    RunInput,
    ScoutResult,
    UserValueOutput,
)

IDEA_KEYS = (
    "title, one_liner, problem, solution, usp, value_proposition, pitch, "
    "target_users (list), architecture, mvp_scope (list), tech_stack (list), "
    "risks (list), unverified_claims (list)"
)

NO_FACTS = (
    "Do not invent facts, statistics, market sizes, competitor names, or citations. "
    "Anything you cannot verify must be phrased as an assumption and listed in unverified_claims."
)

JSON_ONLY = "Return ONLY valid JSON (no markdown fences, no commentary)."


def lang_instruction(lang: str) -> str:
    if lang == "banglish":
        return (
            "Write all natural-language text values in Banglish: Bengali language written in Latin script "
            "(romanized Bengali), e.g. 'Apnar idea ta ...'. Keep JSON keys, technical terms, and product "
            "names in English/original. Do not use Bengali script."
        )
    return "Write all natural-language text values in clear, concise English."


def _json(obj: Any) -> str:
    if isinstance(obj, BaseModel):
        obj = obj.model_dump()
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _issues_json(open_issues: list[OpenIssue]) -> str:
    return _json([i.model_dump() for i in open_issues])


def context_block(inp: RunInput, scout: ScoutResult) -> str:
    lines = [
        f"Theme: {inp.theme.strip() or 'not provided'}",
        f"Rules: {inp.rules.strip() or 'not provided'}",
        f"Judging criteria: {inp.criteria.strip() or 'not provided'}",
        f"Team skills: {inp.skills.strip() or 'not provided'}",
        f"Time budget: {inp.time_budget.strip() or 'not provided'}",
        "Existing solutions (scout):",
    ]
    if scout.used and scout.results:
        for i, r in enumerate(scout.results, 1):
            lines.append(f"{i}. {r.title} — {r.url} — {r.snippet[:240]}")
    elif scout.used:
        lines.append("- Scout found no existing solutions.")
    else:
        lines.append(
            f"- Scout skipped ({scout.skipped_reason or 'unavailable'}). Do NOT assume no competitor exists; "
            "treat novelty as unverified."
        )
    return "\n".join(lines)


def ideator_messages(inp: RunInput, scout: ScoutResult) -> list[dict[str, str]]:
    system = (
        "You are a hackathon idea strategist. Propose ONE strong initial idea that fits the theme, rules, "
        f"judging criteria, team skills, and time budget. {NO_FACTS} {lang_instruction(inp.lang)} "
        f"{JSON_ONLY} Keys: {IDEA_KEYS}."
    )
    user = f"CONTEXT:\n{context_block(inp, scout)}\n\nPropose the initial idea. Return ONLY the JSON object."
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


BUILDER_META: dict[str, dict[str, Any]] = {
    "builder_user_value": {
        "label": "user-value builder",
        "schema": UserValueOutput,
        "keys": "problem, solution, value_proposition, target_users (list), changes (list), unverified_claims (list)",
        "task": (
            "Sharpen the problem, solution, value proposition, and target users. Make the value concrete for a "
            "specific user in the hackathon demo. Keep what already works; fix weaknesses."
        ),
    },
    "builder_feasibility": {
        "label": "technical-feasibility builder",
        "schema": FeasibilityOutput,
        "keys": "architecture, mvp_scope (list), tech_stack (list), risks (list), changes (list), unverified_claims (list)",
        "task": (
            "Design a realistic architecture, an MVP scope buildable within the time budget and team skills, a "
            "tech stack, and risks. Cut over-ambitious parts from the MVP; be specific about what will be demoed."
        ),
    },
    "builder_innovation": {
        "label": "innovation-and-pitch builder",
        "schema": InnovationOutput,
        "keys": "title, one_liner, usp, pitch, changes (list), unverified_claims (list)",
        "task": (
            "Sharpen the title, one-liner, USP, and pitch. Make the idea stand out from obvious alternatives "
            "without inventing facts. The pitch should be a short elevator pitch for judges."
        ),
    },
}


def builder_messages(
    role: str,
    idea: Idea,
    open_issues: list[OpenIssue],
    inp: RunInput,
    scout: ScoutResult,
) -> list[dict[str, str]]:
    meta = BUILDER_META[role]
    system = (
        f"You are the {meta['label']} in a hackathon idea refinement arena. Improve the idea ONLY from your angle. "
        f"Address every open issue relevant to your angle. {NO_FACTS} {lang_instruction(inp.lang)} "
        f"{JSON_ONLY} Keys: {meta['keys']}."
    )
    user = (
        f"CONTEXT:\n{context_block(inp, scout)}\n\n"
        f"CURRENT IDEA (JSON):\n{_json(idea)}\n\n"
        f"OPEN ISSUES (from previous round, may be empty):\n{_issues_json(open_issues)}\n\n"
        f"TASK:\n{meta['task']}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


CRITIC_META: dict[str, dict[str, str]] = {
    "critic_judge": {
        "label": "harsh rejecting judge",
        "task": (
            "Act as the harsh rejecting judge: why would you reject this idea in the preliminary round? "
            "Attack weak problem framing, vague value, unclear demo, and weak fit with the judging criteria."
        ),
    },
    "critic_loopholes": {
        "label": "technical-loophole skeptic",
        "task": (
            "Hunt technical loopholes: infeasible claims, hidden complexity, data/privacy/security issues, "
            "scaling or demo failure modes, and mismatches with the team skills and time budget."
        ),
    },
    "critic_existing": {
        "label": "'this already exists' critic",
        "task": (
            "Ask 'this already exists'. Use the scout findings above when available; otherwise flag novelty as "
            "unverified and say what evidence would settle it. Do not fabricate specific products."
        ),
    },
}


def critic_messages(
    role: str,
    idea: Idea,
    open_issues: list[OpenIssue],
    inp: RunInput,
    scout: ScoutResult,
) -> list[dict[str, str]]:
    meta = CRITIC_META[role]
    system = (
        f"You are the {meta['label']} in a hackathon idea arena. Find reasons the idea would FAIL the preliminary "
        "round. Be harsh, specific, and fair. Return at most 4 objections, strongest first. Every objection MUST "
        "include severity (high|medium|low), reason, fix (what would fix it), and target (which part of the idea). "
        "Keep each field to 1-2 short sentences. Do not invent facts, statistics, or specific competitor names; "
        f"phrase suspicions as risks to verify. {lang_instruction(inp.lang)} "
        f"{JSON_ONLY} Keys: verdict (string), objections (list of {{severity, reason, fix, target}})."
    )
    user = (
        f"CONTEXT:\n{context_block(inp, scout)}\n\n"
        f"CURRENT IDEA (JSON):\n{_json(idea)}\n\n"
        f"OPEN ISSUES (from previous round, may be empty):\n{_issues_json(open_issues)}\n\n"
        f"TASK:\n{meta['task']}"
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def moderator_messages(
    idea: Idea,
    open_issues: list[OpenIssue],
    builder_outputs: dict[str, dict[str, Any]],
    objections: list[dict[str, Any]],
    inp: RunInput,
    scout: ScoutResult,
) -> list[dict[str, str]]:
    system = (
        "You are the impartial moderator of a hackathon idea arena. Rule on EVERY objection by its exact id: "
        "accept (valid) or reject (invalid/not worth it) with a reason. For accepted objections set "
        "resolved=true ONLY if updated_idea already fixes it; otherwise resolved=false so it stays open for the "
        "next round. Merge the useful builder proposals and accepted fixes into a complete updated idea. Score "
        "the updated idea against the judging criteria: one entry per criterion with score 0-100, weight "
        "(relative importance), and short reason. Keep updated_idea fields and each reason to 1-2 concise "
        "sentences so the JSON fits in the token budget. architecture must be a single plain-text string "
        "(not an object), and list fields must be lists of short strings. Do not invent facts, statistics, or citations; keep unverified "
        f"claims in unverified_claims. {lang_instruction(inp.lang)} {JSON_ONLY} Keys: decisions (list of "
        "{objection_id, decision: 'accept'|'reject', reason, resolved}), updated_idea (object with keys: "
        f"{IDEA_KEYS}), criteria_scores (list of {{criterion, score, weight, reason}}), score_rationale (string)."
    )
    user = (
        f"CONTEXT:\n{context_block(inp, scout)}\n\n"
        f"CURRENT IDEA (JSON):\n{_json(idea)}\n\n"
        f"OPEN ISSUES (from previous round, may be empty):\n{_issues_json(open_issues)}\n\n"
        f"BUILDER PROPOSALS (JSON):\n{_json(builder_outputs)}\n\n"
        f"CRITIC OBJECTIONS (JSON):\n{_json(objections)}\n\n"
        "Rule on every objection id listed above. Return the JSON object."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def fresh_judge_messages(idea: Idea, inp: RunInput) -> list[dict[str, str]]:
    criteria = inp.criteria.strip() or (
        "Not provided; use standard hackathon preliminary criteria "
        "(problem clarity, novelty, feasibility, impact, demo readiness)."
    )
    system = (
        "You are a fresh judge for a hackathon preliminary round. You see ONLY the final idea and the judging "
        "criteria; you have no debate history. Score strictly against each criterion (0-100 each, weight = "
        "relative importance, short reason). Give a verdict (strong_accept|accept|borderline|reject), short "
        "summary, strengths, weaknesses, the tough questions judges would ask with answers grounded ONLY in the "
        "idea (if the idea lacks evidence, set evidence_in_idea=false and say what is missing; do not invent "
        f"facts or statistics), and remaining risks. {lang_instruction(inp.lang)} {JSON_ONLY} Keys: "
        "criteria_scores (list of {criterion, score, weight, reason}), verdict, summary, strengths (list), "
        "weaknesses (list), judge_qa (list of {question, answer, evidence_in_idea}), remaining_risks (list)."
    )
    user = (
        f"JUDGING CRITERIA:\n{criteria}\n\n"
        f"FINAL IDEA (JSON):\n{_json(idea)}\n\n"
        "Return the JSON object."
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


__all__ = [
    "BUILDER_META",
    "CRITIC_META",
    "CriticOutput",
    "FeasibilityOutput",
    "FreshJudgeOutput",
    "InnovationOutput",
    "ModeratorOutput",
    "UserValueOutput",
    "builder_messages",
    "context_block",
    "critic_messages",
    "fresh_judge_messages",
    "ideator_messages",
    "moderator_messages",
]
