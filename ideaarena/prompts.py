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
    "Do not introduce ANY number, percentage, rate, time saving, count, price, or statistic unless it "
    "appears verbatim in the user's input or a cited Scout result. Never turn an assumption into a metric; "
    "keep qualitative claims qualitative. Anything you cannot verify must be phrased as an assumption and "
    "listed in unverified_claims."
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
            "tech stack, and risks. Cut over-ambitious parts from the MVP; be specific about what will be demoed. "
            "Prefer pretrained models and off-the-shelf libraries or hosted APIs over training or building models "
            "from scratch, and say which one you would use."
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


def builder_rebuttal_messages(
    idea: Idea,
    objections: list[dict[str, Any]],
    inp: RunInput,
    scout: ScoutResult,
) -> list[dict[str, str]]:
    system = (
        "You are the technical-feasibility builder in a hackathon idea arena answering critic objections BEFORE "
        "the moderator decides what to cut. For each objection id, decide whether the concern is actually "
        "infeasible within the team skills and time budget. Explicitly consider pretrained models, off-the-shelf "
        "libraries, hosted APIs, and open-source components before agreeing that a feature is infeasible. "
        "Identify features from the USER'S ORIGINAL IDEA that are core and must not be removed; if a feasible "
        "approach exists (including a pretrained model or API), say so and describe it briefly. Only set "
        "keep_core_feature=false when no feasible approach exists within the rules, skills, and time budget. "
        f"{NO_FACTS} {lang_instruction(inp.lang)} {JSON_ONLY} Keys: rebuttals (list of "
        "{objection_id, response, feasible_approach, keep_core_feature (bool)}), core_features_to_keep (list)."
    )
    user = (
        f"CONTEXT:\n{context_block(inp, scout)}\n\n"
        f"USER'S ORIGINAL IDEA:\n{inp.idea.strip() or '(not provided; ideator drafted the initial idea)'}\n\n"
        f"CURRENT IDEA (JSON):\n{_json(idea)}\n\n"
        f"CRITIC OBJECTIONS (JSON):\n{_json(objections)}\n\n"
        "Answer every objection id listed above. Return ONLY the JSON object."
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
            "scaling or demo failure modes, and mismatches with the team skills and time budget. Before calling "
            "a feature infeasible, consider whether pretrained models, existing libraries, or hosted APIs could "
            "implement it; if so, frame the objection as a risk to verify rather than a reason to cut it."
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
    inp: RunInput,
    scout: ScoutResult,
) -> list[dict[str, str]]:
    meta = CRITIC_META[role]
    system = (
        f"You are the {meta['label']} in a hackathon idea arena. Find reasons the CURRENT IDEA would FAIL "
        "the preliminary round. Review ONLY the CURRENT IDEA below; there is no debate history. Do not "
        "reference previous rounds, previous objections, or any claim not present in CURRENT IDEA. Every "
        "quotation in reason/fix/target MUST appear verbatim in CURRENT IDEA; objections quoting absent text "
        "or mentioning numbers not in user input or cited Scout results will be rejected by code. Do not "
        "duplicate another objection. Be harsh, specific, and fair. Return at most 4 objections, strongest "
        "first. Every objection MUST include severity (high|medium|low), reason, fix (what would fix it), and "
        "target (which part of the idea). Keep each field to 1-2 short sentences. Do not invent facts, "
        "statistics, or specific competitor names; phrase suspicions as risks to verify. "
        f"{lang_instruction(inp.lang)} "
        f"{JSON_ONLY} Keys: verdict (string), objections (list of {{severity, reason, fix, target}})."
    )
    user = (
        f"CONTEXT:\n{context_block(inp, scout)}\n\n"
        f"CURRENT IDEA (JSON):\n{_json(idea)}\n\n"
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
    rebuttals: list[dict[str, Any]] | None = None,
    core_features_to_keep: list[str] | None = None,
) -> list[dict[str, str]]:
    system = (
        "You are the impartial moderator of a hackathon idea arena. Rule on EVERY objection by its exact id: "
        "accept (valid) or reject (invalid/not worth it) with a reason. For accepted objections set "
        "resolved=true ONLY if updated_idea already fixes it; otherwise resolved=false so it stays open for the "
        "next round. Merge the useful builder proposals and accepted fixes into a complete updated idea. Use "
        "ONLY numbers that appear in the user's input, the CURRENT IDEA, or cited Scout results. Never add a "
        "percentage, retention rate, time saving, count, or other metric that is not already present; "
        "unsupported numeric claims will be removed by code and penalized. Check the merged idea for "
        "contradictions with rules and target users (for example: shared record vs localStorage-only storage, "
        "English-only UI for low-literacy/Bangla users, extra hardware vs low-end phones) and avoid them. "
        "Builder rebuttals answer the critic objections, including whether pretrained models, libraries, or "
        "hosted APIs make a feature feasible. Before removing any core feature of the USER'S ORIGINAL IDEA, "
        "you MUST read the builder rebuttals: if a builder gives a feasible approach, keep the feature and "
        "adopt that approach instead of cutting it. Only remove a core feature if the builder confirms it is "
        "infeasible within the team skills and time budget or the rules forbid it. "
        "Score the updated idea against the judging criteria: one entry per criterion with score 0-100 and a "
        "short reason, using the criterion names from the judging criteria. Weights are applied in code from "
        "the judging criteria, so the weight field is ignored. Keep updated_idea fields and each reason to 1-2 "
        "concise sentences so the JSON fits in the token budget. architecture must be a single plain-text "
        "string (not an object), and list fields must be lists of short strings. Do not invent facts, "
        "statistics, or citations; keep unverified "
        f"claims in unverified_claims. {lang_instruction(inp.lang)} {JSON_ONLY} Keys: decisions (list of "
        "{objection_id, decision: 'accept'|'reject', reason, resolved}), updated_idea (object with keys: "
        f"{IDEA_KEYS}), criteria_scores (list of {{criterion, score, weight, reason}}), score_rationale (string)."
    )
    user = (
        f"CONTEXT:\n{context_block(inp, scout)}\n\n"
        f"USER'S ORIGINAL IDEA:\n{inp.idea.strip() or '(not provided; ideator drafted the initial idea)'}\n\n"
        f"CURRENT IDEA (JSON):\n{_json(idea)}\n\n"
        f"OPEN ISSUES (from previous round, may be empty):\n{_issues_json(open_issues)}\n\n"
        f"BUILDER PROPOSALS (JSON):\n{_json(builder_outputs)}\n\n"
        f"BUILDER REBUTTALS (JSON):\n{_json(rebuttals or [])}\n\n"
        f"CORE FEATURES TO KEEP (JSON):\n{_json(core_features_to_keep or [])}\n\n"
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
        "You are an independent fresh judge for a hackathon preliminary round. You see ONLY the idea under "
        "review and the judging criteria; you have no debate history. Score strictly against each criterion "
        "(0-100 each, short reason), using the criterion names from the judging criteria. Weights are applied "
        "in code from the judging criteria, so the weight field is ignored. Give a verdict "
        "(strong_accept|accept|borderline|reject), short summary, strengths, weaknesses, the tough questions "
        "judges would ask, and remaining risks. For EVERY judge question you MUST provide: (1) answer: a "
        "defensible, honest answer grounded only in the idea and criteria — never reply only that proof is "
        "missing; state what the idea establishes and how the team can defend the point, (2) evidence_in_idea: "
        "true only if the idea itself contains evidence, and (3) evidence_to_collect: a non-empty list of 1-3 "
        "concrete artifacts, tests, interviews, or data the team should collect before judging (describe what "
        "to collect, never invent results or numbers). Do not invent facts, statistics, or numbers not present "
        f"in the idea or criteria. {lang_instruction(inp.lang)} {JSON_ONLY} Keys: "
        "criteria_scores (list of {criterion, score, weight, reason}), verdict, summary, strengths (list), "
        "weaknesses (list), judge_qa (list of {question, answer, evidence_in_idea, evidence_to_collect (list)}), "
        "remaining_risks (list)."
    )
    user = (
        f"JUDGING CRITERIA:\n{criteria}\n\n"
        f"IDEA UNDER REVIEW (JSON):\n{_json(idea)}\n\n"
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
    "builder_rebuttal_messages",
    "context_block",
    "critic_messages",
    "fresh_judge_messages",
    "ideator_messages",
    "moderator_messages",
]
