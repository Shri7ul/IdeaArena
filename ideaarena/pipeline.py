"""Debate pipeline: scout -> builders -> critics -> moderator -> rounds -> fresh judge."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import Config, Redactor, load_tavily_keys
from .keys import KeyPool
from .models import (
    CriticOutput,
    Decision,
    FeasibilityOutput,
    FreshJudgeOutput,
    Idea,
    InnovationOutput,
    ModeratorOutput,
    OpenIssue,
    RebuttalOutput,
    RunInput,
    ScoutResult,
    UserValueOutput,
    apply_criteria_weights,
    parse_criteria_weights,
)
from .prompts import (
    builder_messages,
    builder_rebuttal_messages,
    critic_messages,
    fresh_judge_messages,
    ideator_messages,
    moderator_messages,
)
from .report import write_outputs
from .router import (
    ModelChoice,
    Router,
    RouterError,
    fetch_all_models,
    resolve_role_models,
)
from .scout import run_scout
from .validation import (
    allowed_claims,
    dedupe_removed_claims,
    detect_contradictions,
    is_near_duplicate,
    objection_allowed_claims,
    objection_rejection_reason,
    sanitize_idea,
    sanitize_judge_output,
    sanitize_json_text,
    sanitize_text,
)

BUILDER_ROLES = ["builder_user_value", "builder_feasibility", "builder_innovation"]
CRITIC_ROLES = ["critic_judge", "critic_loopholes", "critic_existing"]
REQUIRED_ROLES = BUILDER_ROLES + CRITIC_ROLES + ["moderator", "fresh_judge"]

UNSUPPORTED_CLAIM_PENALTY = 5.0
MAX_UNSUPPORTED_PENALTY = 20.0
CONTRADICTION_PENALTY = 5.0
MAX_CONTRADICTION_PENALTY = 15.0

# Per-role token requests; Router always caps these by limits.max_tokens_per_call.
ROLE_MAX_TOKENS = {
    "ideator": 1400,
    "builder_user_value": 1400,
    "builder_feasibility": 1400,
    "builder_innovation": 1400,
    "critic_judge": 1600,
    "critic_loopholes": 1600,
    "critic_existing": 1600,
    "moderator": 2600,
    "fresh_judge": 1800,
}


class PipelineError(RuntimeError):
    """Raised when the run cannot proceed (no models, missing roles, ...)."""


@dataclass
class RunResult:
    out_dir: Path
    final_path: Path
    debate_path: Path
    scores_path: Path
    final_score: float
    moderator_score: float
    rounds_run: int
    stop_reason: str
    calls_used: int
    scores: dict[str, Any]


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = str(item).strip()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _first_line(text: str, limit: int = 160) -> str:
    for line in text.splitlines():
        line = line.strip().lstrip("#-* ").strip()
        if line:
            return line[:limit]
    return ""


def _apply_builder_output(merged: Idea, role: str, out: Any) -> None:
    if role == "builder_user_value":
        merged.problem = out.problem
        merged.solution = out.solution
        merged.value_proposition = out.value_proposition
        if out.target_users:
            merged.target_users = list(out.target_users)
        if not merged.usp.strip():
            merged.usp = out.value_proposition
    elif role == "builder_feasibility":
        merged.architecture = out.architecture
        merged.mvp_scope = list(out.mvp_scope)
        merged.tech_stack = list(out.tech_stack)
        merged.risks = list(out.risks)
    elif role == "builder_innovation":
        merged.title = out.title
        merged.one_liner = out.one_liner
        merged.usp = out.usp
        if out.pitch.strip():
            merged.pitch = out.pitch


def _preserve_missing(updated: Idea, previous: Idea) -> Idea:
    """Fill fields the moderator accidentally left blank from the previous idea."""
    text_fields = (
        "title",
        "one_liner",
        "problem",
        "solution",
        "usp",
        "value_proposition",
        "pitch",
        "architecture",
    )
    list_fields = ("target_users", "mvp_scope", "tech_stack")
    for field in text_fields:
        if not str(getattr(updated, field)).strip() and str(getattr(previous, field)).strip():
            setattr(updated, field, getattr(previous, field))
    for field in list_fields:
        if not getattr(updated, field) and getattr(previous, field):
            setattr(updated, field, list(getattr(previous, field)))
    return updated


def _build_score_drop_issue(
    round_no: int,
    score: float,
    best_score: float,
    best_round: int,
    new_scores: list[Any],
    best_scores: list[Any],
    rationale: str,
) -> OpenIssue:
    """Explain why the score dropped so the next round can address it from the best idea."""
    best_by_name = {c.criterion.strip().lower(): c for c in best_scores}
    drops: list[tuple[float, str, float, float]] = []
    for c in new_scores:
        prev = best_by_name.get(c.criterion.strip().lower())
        if prev is not None and c.score < prev.score - 1e-9:
            drops.append((prev.score - c.score, c.criterion, prev.score, c.score))
    drops.sort(key=lambda d: (-d[0], d[1]))
    if drops:
        drop_text = "; ".join(f"{name} {old:g}->{new:g}" for _, name, old, new in drops[:4])
    else:
        drop_text = "overall weighted score fell"
    rationale_text = (rationale or "").strip() or "no rationale given"
    reason = (
        f"Round {round_no} score ({score:.2f}) dropped below best round {best_round} ({best_score:.2f}). "
        f"Criteria drops: {drop_text}. Moderator rationale: {rationale_text[:400]}"
    )
    fix = (
        f"Start from the best version (round {best_round}) and fix what caused the drop: "
        f"{drop_text}. Keep the strengths of the best version while addressing these criteria."
    )
    return OpenIssue(
        id=f"r{round_no}-score-drop",
        severity="high",
        reason=reason,
        fix=fix,
        source="score_drop",
        round=round_no,
    )


def _resolve_output_dir(runs_dir: str | Path, timestamp: str | None) -> tuple[Path, str]:
    ts = timestamp or datetime.now().strftime("%Y%m%d-%H%M%S")
    base = Path(runs_dir)
    out = base / ts
    suffix = 2
    while out.exists():
        out = base / f"{ts}-{suffix}"
        suffix += 1
    return out, out.name


def run_pipeline(
    inp: RunInput,
    config: Config,
    pool: KeyPool,
    *,
    runs_dir: str | Path = "runs",
    completion_fn: Callable[..., Any] | None = None,
    http_get: Callable[..., Any] | None = None,
    http_post: Callable[..., Any] | None = None,
    tavily_keys: list[str] | None = None,
    notify: Callable[[str], None] | None = None,
    timestamp: str | None = None,
) -> RunResult:
    def say(msg: str) -> None:
        if notify:
            notify(msg)

    limits = config.limits
    max_rounds = max(1, min(3, int(limits.max_rounds)))
    if tavily_keys is None:
        tavily_keys = load_tavily_keys()
    redactor = Redactor(pool.all_values() + list(tavily_keys or []))
    warnings: list[str] = []

    def warn(msg: str) -> None:
        safe = redactor(msg)
        warnings.append(safe)
        say(f"Warning: {safe}")

    # 1. Live model discovery + role resolution
    say("Fetching live model lists from providers...")
    catalog = fetch_all_models(config, pool, redactor=redactor, http_get=http_get)
    models_by_provider = catalog.models
    for w in catalog.warnings:
        warn(w)
    resolved, resolve_warnings = resolve_role_models(
        config, pool, models_by_provider, paid_models=catalog.paid_models
    )
    for w in resolve_warnings:
        warn(w)

    needed_roles = list(REQUIRED_ROLES)
    if not inp.idea.strip():
        needed_roles = ["ideator"] + needed_roles
    missing = [r for r in needed_roles if r not in resolved]
    if missing:
        raise PipelineError(
            "No live model could be resolved for role(s): "
            + ", ".join(missing)
            + ". Check API keys and provider connectivity."
        )
    if not any(pool.has_keys(p) for p in config.providers):
        raise PipelineError("No provider API keys configured.")

    say(
        "Models: "
        + ", ".join(f"{r}={m.label}" for r, m in resolved.items())
    )

    router = Router(
        config,
        pool,
        models_by_provider,
        resolved,
        completion_fn=completion_fn,
        redactor=redactor,
        clock=pool.clock,
    )
    # Keep the configured resolution report intact; pinning the independent judge
    # updates only the router's working copy.
    router.resolved = dict(router.resolved)

    # 2. Scout
    scout: ScoutResult = run_scout(
        inp.idea.strip() or inp.theme.strip(),
        inp.theme,
        tavily_keys,
        config,
        http_post=http_post,
        redactor=redactor,
    )
    if scout.used:
        say(f"Scout: {len(scout.results)} existing solution(s) found.")
    else:
        warn(f"Scout skipped: {scout.skipped_reason}")

    allowed_nums = allowed_claims(inp, scout)
    objection_nums = objection_allowed_claims(inp, scout)
    criteria_weights = parse_criteria_weights(inp.criteria)
    quote_context_parts = [inp.theme, inp.rules, inp.criteria, inp.skills, inp.time_budget]
    if scout.used:
        for item in scout.results:
            quote_context_parts.extend([item.title, item.url, item.snippet])
    quote_context = "\n".join(quote_context_parts)

    # 3. Initial idea (user-provided or ideator-drafted)
    if inp.idea.strip():
        raw = inp.idea.strip()
        current_idea = Idea(
            title="Initial idea",
            one_liner=_first_line(raw),
            solution=raw,
            pitch=raw,
        )
    else:
        say("No idea provided — ideator is drafting an initial idea...")
        current_idea, _ = router.call_json(
            "ideator", ideator_messages(inp, scout), Idea, max_tokens=ROLE_MAX_TOKENS["ideator"]
        )
        current_idea, initial_removed = sanitize_idea(current_idea, allowed_nums)
        if initial_removed:
            warn(
                "Removed unsupported numeric claim(s) from ideator draft: "
                + "; ".join(c["text"] for c in initial_removed[:5])
            )
        say(f"Ideator drafted: {current_idea.title or current_idea.one_liner}")

    # 4. Rounds
    open_issues: list[OpenIssue] = []
    round_records: list[dict[str, Any]] = []
    seen_objections: list[tuple[str, str]] = []
    stop_reason = ""
    best_idea: Idea = current_idea.model_copy(deep=True)
    best_score: float | None = None
    best_round: int | None = None
    best_criteria_scores: list[Any] = []
    best_open_issues: list[OpenIssue] = []
    best_judged = False
    best_judge_output: FreshJudgeOutput | None = None
    best_judge_provider = ""
    best_judge_model = ""
    best_moderator_score: float | None = None
    best_moderator_raw_score: float | None = None
    best_raw_judge_score: float | None = None
    best_penalty = 0.0
    best_contradictions: list[dict[str, Any]] = []
    best_removed_claims: list[dict[str, Any]] = []

    for round_no in range(1, max_rounds + 1):
        say(f"Round {round_no}/{max_rounds}: builders...")

        # Builders (each returns only its slice; merged into a candidate idea)
        candidate = current_idea.model_copy(deep=True)
        builder_records: list[dict[str, Any]] = []
        builder_outputs: dict[str, dict[str, Any]] = {}
        builder_removed: list[dict[str, Any]] = []
        for role in BUILDER_ROLES:
            schema = {
                "builder_user_value": UserValueOutput,
                "builder_feasibility": FeasibilityOutput,
                "builder_innovation": InnovationOutput,
            }[role]
            out, res = router.call_json(
                role,
                builder_messages(role, current_idea, open_issues, inp, scout),
                schema,
                max_tokens=ROLE_MAX_TOKENS[role],
            )
            _apply_builder_output(candidate, role, out)
            candidate.unverified_claims = _dedupe(
                list(candidate.unverified_claims) + list(out.unverified_claims)
            )
            clean_output, output_removed = sanitize_json_text(out.model_dump(), allowed_nums, role)
            builder_removed.extend(output_removed)
            builder_outputs[role] = clean_output
            builder_records.append(
                {
                    "role": role,
                    "provider": res.provider,
                    "model": res.model,
                    "changes": list(clean_output.get("changes", [])),
                    "unverified_claims": list(clean_output.get("unverified_claims", [])),
                    "output": clean_output,
                    "removed_unsupported_claims": output_removed,
                }
            )
        candidate, candidate_removed = sanitize_idea(candidate, allowed_nums)
        builder_removed = dedupe_removed_claims(builder_removed + candidate_removed)

        # Critics (review ONLY the current candidate idea + context; no history/open issues)
        say(f"Round {round_no}/{max_rounds}: critics...")
        critic_records: list[dict[str, Any]] = []
        objections: list[dict[str, Any]] = []
        filtered_objections: list[dict[str, Any]] = []
        for role in CRITIC_ROLES:
            out, res = router.call_json(
                role,
                critic_messages(role, candidate, inp, scout),
                CriticOutput,
                max_tokens=ROLE_MAX_TOKENS[role],
            )
            short = role.replace("critic_", "")
            record_objs: list[dict[str, Any]] = []
            rejected_objs: list[dict[str, Any]] = []
            for idx, obj in enumerate(out.objections, 1):
                rejection = objection_rejection_reason(
                    obj, candidate, objection_nums, quote_context
                )
                if not rejection:
                    duplicate_of = next(
                        (
                            prev_id
                            for prev_id, prev_reason in seen_objections
                            if is_near_duplicate(obj.reason, prev_reason)
                        ),
                        None,
                    )
                    if duplicate_of:
                        rejection = f"near-duplicate of {duplicate_of}"
                if rejection:
                    rejected = {
                        "severity": obj.severity,
                        "reason": obj.reason,
                        "fix": obj.fix,
                        "target": obj.target,
                        "rejection_reason": rejection,
                    }
                    rejected_objs.append(rejected)
                    filtered_objections.append({"role": role, **rejected})
                    continue
                oid = f"r{round_no}-{short}-{idx}"
                payload_obj = {
                    "id": oid,
                    "source": role,
                    "severity": obj.severity,
                    "reason": obj.reason,
                    "fix": obj.fix,
                    "target": obj.target,
                }
                objections.append(payload_obj)
                record_objs.append(payload_obj)
                seen_objections.append((oid, obj.reason))
            critic_records.append(
                {
                    "role": role,
                    "provider": res.provider,
                    "model": res.model,
                    "verdict": out.verdict,
                    "objections": record_objs,
                    "rejected_objections": rejected_objs,
                }
            )

        # Builders answer critic objections (including feasibility/pretrained-model claims)
        # BEFORE the moderator decides whether to cut any core feature of the user's idea.
        say(f"Round {round_no}/{max_rounds}: builder rebuttal...")
        rebuttal_out, rebuttal_res = router.call_json(
            "builder_feasibility",
            builder_rebuttal_messages(candidate, objections, inp, scout),
            RebuttalOutput,
            max_tokens=ROLE_MAX_TOKENS["builder_feasibility"],
        )
        rebuttals_payload: list[dict[str, Any]] = []
        rebuttal_removed: list[dict[str, Any]] = []
        for idx, item in enumerate(rebuttal_out.rebuttals):
            response_text, found = sanitize_text(
                item.response, allowed_nums, f"builder_rebuttal.rebuttals[{idx}].response"
            )
            rebuttal_removed.extend(found)
            if len(response_text.strip()) < 2:
                response_text = (
                    "No feasible approach confirmed; evaluate within the team skills and time budget."
                )
            approach_text, found = sanitize_text(
                item.feasible_approach,
                allowed_nums,
                f"builder_rebuttal.rebuttals[{idx}].feasible_approach",
            )
            rebuttal_removed.extend(found)
            rebuttals_payload.append(
                {
                    "objection_id": item.objection_id,
                    "response": response_text.strip(),
                    "feasible_approach": approach_text.strip(),
                    "keep_core_feature": item.keep_core_feature,
                }
            )
        core_features_to_keep: list[str] = []
        for idx, feature in enumerate(rebuttal_out.core_features_to_keep):
            clean_feature, found = sanitize_text(
                str(feature),
                allowed_nums,
                f"builder_rebuttal.core_features_to_keep[{idx}]",
            )
            rebuttal_removed.extend(found)
            if clean_feature.strip():
                core_features_to_keep.append(clean_feature.strip())
        rebuttal_record = {
            "role": "builder_feasibility",
            "provider": rebuttal_res.provider,
            "model": rebuttal_res.model,
            "rebuttals": rebuttals_payload,
            "core_features_to_keep": core_features_to_keep,
            "removed_unsupported_claims": dedupe_removed_claims(rebuttal_removed),
        }

        # Moderator: rule on every objection, update the idea, score against criteria
        say(f"Round {round_no}/{max_rounds}: moderator...")
        mod_out, mod_res = router.call_json(
            "moderator",
            moderator_messages(
                candidate,
                open_issues,
                builder_outputs,
                objections,
                inp,
                scout,
                rebuttals_payload,
                core_features_to_keep,
            ),
            ModeratorOutput,
            max_tokens=ROLE_MAX_TOKENS["moderator"],
        )

        obj_by_id = {o["id"]: o for o in objections}
        decided: dict[str, Decision] = {}
        for d in mod_out.decisions:
            oid = d.objection_id.strip()
            if oid not in obj_by_id:
                for known in obj_by_id:
                    if known.lower() == oid.lower():
                        oid = known
                        break
            if oid in obj_by_id and oid not in decided:
                decided[oid] = d.model_copy(update={"objection_id": oid})

        final_decisions: list[Decision] = []
        pairs: list[tuple[dict[str, Any], Decision]] = []
        for obj in objections:
            d = decided.get(obj["id"])
            if d is None:
                d = Decision(
                    objection_id=obj["id"],
                    decision="accept",
                    reason="Moderator did not rule on this objection; kept open.",
                    resolved=False,
                )
            final_decisions.append(d)
            pairs.append((obj, d))

        round_open_issues = [
            OpenIssue(
                id=obj["id"],
                severity=obj["severity"],
                reason=obj["reason"],
                fix=obj["fix"],
                source=obj["source"],
                round=round_no,
            )
            for obj, d in pairs
            if d.decision == "accept" and not d.resolved
        ]

        round_idea = _preserve_missing(mod_out.updated_idea, candidate)
        round_idea, idea_removed = sanitize_idea(round_idea, allowed_nums)
        round_idea = _preserve_missing(round_idea, candidate)

        rationale, rationale_removed = sanitize_text(
            mod_out.score_rationale, allowed_nums, "score_rationale"
        )
        mod_criteria = []
        criteria_removed: list[dict[str, Any]] = []
        for criterion in mod_out.criteria_scores:
            clean_reason, found = sanitize_text(
                criterion.reason, allowed_nums, f"criterion:{criterion.criterion}"
            )
            criteria_removed.extend(found)
            mod_criteria.append(criterion.model_copy(update={"reason": clean_reason}))
        mod_criteria, moderator_raw_score = apply_criteria_weights(mod_criteria, criteria_weights)

        removed_claims = dedupe_removed_claims(
            idea_removed + rationale_removed + criteria_removed
        )
        unsupported_penalty = min(
            MAX_UNSUPPORTED_PENALTY, UNSUPPORTED_CLAIM_PENALTY * len(removed_claims)
        )

        contradictions = detect_contradictions(round_idea, inp)
        contradiction_penalty = min(
            MAX_CONTRADICTION_PENALTY, CONTRADICTION_PENALTY * len(contradictions)
        )
        total_penalty = round(unsupported_penalty + contradiction_penalty, 2)

        code_issues: list[OpenIssue] = []
        if removed_claims:
            removed_text = "; ".join(c["text"] for c in removed_claims[:5])
            code_issues.append(
                OpenIssue(
                    id=f"r{round_no}-unsupported-numbers",
                    severity="high",
                    reason=(
                        "Removed unsupported numeric claim(s) not present in user input or cited "
                        f"sources: {removed_text}"
                    ),
                    fix=(
                        "Do not add percentages, time savings, retention rates, counts, or other metrics "
                        "unless they appear in user input or cited sources; keep claims qualitative or list "
                        "them as assumptions to validate."
                    ),
                    source="unsupported_claims",
                    round=round_no,
                )
            )
        for contradiction in contradictions:
            code_issues.append(
                OpenIssue(
                    id=f"r{round_no}-contradiction-{contradiction['key']}",
                    severity=contradiction.get("severity", "high"),
                    reason=contradiction["reason"],
                    fix=contradiction["fix"],
                    source="contradiction",
                    round=round_no,
                )
            )
        round_open_issues = code_issues + round_open_issues

        # Independent judge: same role/model every round, sees ONLY the sanitized round idea + criteria.
        say(f"Round {round_no}/{max_rounds}: independent judge...")
        judge_ok = False
        judge_provider = ""
        judge_model = ""
        judge_removed: list[dict[str, Any]] = []
        judge_weighted_score: float | None = None
        try:
            round_judge, judge_res = router.call_json(
                "fresh_judge",
                fresh_judge_messages(round_idea, inp),
                FreshJudgeOutput,
                max_tokens=ROLE_MAX_TOKENS["fresh_judge"],
            )
            judge_provider, judge_model = judge_res.provider, judge_res.model
            judge_ok = bool(round_judge.criteria_scores)
            if judge_ok:
                round_judge, judge_removed = sanitize_judge_output(round_judge, allowed_nums)
                judge_criteria, judge_weighted_score = apply_criteria_weights(
                    round_judge.criteria_scores, criteria_weights
                )
                round_judge = round_judge.model_copy(update={"criteria_scores": judge_criteria})
                # Pin the same independent judge model for all later rounds.
                router.resolved["fresh_judge"] = ModelChoice(judge_provider, judge_model)
        except RouterError as exc:
            msg = redactor(f"Fresh judge failed (round {round_no}): {exc}")[:320]
            warn(msg)
            round_judge = FreshJudgeOutput(
                criteria_scores=[],
                verdict="unavailable",
                summary=msg,
                remaining_risks=[],
            )

        moderator_score = round(max(0.0, moderator_raw_score - total_penalty), 2)
        if judge_ok:
            raw_judge_score: float | None = judge_weighted_score
            score = round(max(0.0, float(raw_judge_score or 0.0) - total_penalty), 2)
            score_source = "independent_judge"
            round_criteria = round_judge.criteria_scores
        else:
            raw_judge_score = None
            score = round(max(0.0, moderator_raw_score - total_penalty), 2)
            score_source = "moderator_fallback"
            round_criteria = mod_criteria

        best_before = best_score
        best_round_before = best_round
        score_drop = best_before is not None and score < best_before
        gain: float | None = None
        if best_before is not None:
            gain = round((score - best_before) / max(best_before, 1.0), 4)

        better = False
        if best_score is None:
            better = True
        elif judge_ok and not best_judged:
            better = True
        elif judge_ok == best_judged and score > best_score:
            better = True
        if better:
            best_score = score
            best_idea = round_idea.model_copy(deep=True)
            best_round = round_no
            best_criteria_scores = [c.model_copy(deep=True) for c in round_criteria]
            best_open_issues = list(round_open_issues)
            best_judged = judge_ok
            best_judge_output = round_judge.model_copy(deep=True)
            best_judge_provider = judge_provider
            best_judge_model = judge_model
            best_moderator_score = moderator_score
            best_moderator_raw_score = moderator_raw_score
            best_raw_judge_score = raw_judge_score
            best_penalty = total_penalty
            best_contradictions = list(contradictions)
            best_removed_claims = list(removed_claims)

        stop_this_round = False
        round_stop_reason = ""
        restarted_from_best = False
        drop_issue: OpenIssue | None = None
        drop_note = ""
        if score_drop:
            if round_no < max_rounds:
                drop_issue = _build_score_drop_issue(
                    round_no,
                    score,
                    float(best_before),
                    int(best_round_before),
                    round_criteria,
                    best_criteria_scores,
                    rationale,
                )
                current_idea = best_idea.model_copy(deep=True)
                open_issues = [drop_issue] + [i.model_copy(deep=True) for i in best_open_issues]
                restarted_from_best = True
                drop_note = (
                    f"Score dropped from best {best_before:.2f} (round {best_round_before}) to {score:.2f}; "
                    f"not convergence. Round {round_no + 1} restarts from the best version and addresses "
                    f"issue '{drop_issue.id}'."
                )
            else:
                round_stop_reason = f"Reached max rounds ({max_rounds})."
                stop_reason = round_stop_reason
                stop_this_round = True
                current_idea = best_idea.model_copy(deep=True)
                drop_note = (
                    f"Score dropped from best {best_before:.2f} (round {best_round_before}) to {score:.2f}; "
                    f"final uses the best version from round {best_round}."
                )
        elif gain is not None and gain < float(limits.stop_gain_threshold):
            round_stop_reason = (
                f"Score gain {gain * 100:.1f}% is below {limits.stop_gain_threshold * 100:.0f}% threshold."
            )
            stop_reason = round_stop_reason
            stop_this_round = True
            current_idea = best_idea.model_copy(deep=True)
        elif round_no == max_rounds:
            round_stop_reason = f"Reached max rounds ({max_rounds})."
            stop_reason = round_stop_reason
            stop_this_round = True
            current_idea = best_idea.model_copy(deep=True)
        else:
            current_idea = round_idea
            open_issues = round_open_issues

        round_records.append(
            {
                "round": round_no,
                "score": score,
                "score_source": score_source,
                "moderator_score": moderator_score,
                "moderator_raw_score": moderator_raw_score,
                "raw_judge_score": raw_judge_score,
                "unsupported_claim_penalty": unsupported_penalty,
                "contradiction_penalty": contradiction_penalty,
                "score_penalty": total_penalty,
                "removed_unsupported_claims": removed_claims,
                "judge_narrative_removed_claims": judge_removed,
                "builder_removed_claims": builder_removed,
                "contradictions": contradictions,
                "gain": gain,
                "score_drop": score_drop,
                "score_drop_note": drop_note,
                "restarted_from_best": restarted_from_best,
                "drop_issue": drop_issue.model_dump() if drop_issue else None,
                "best_score_after": best_score,
                "best_round_after": best_round,
                "criteria_scores": [c.model_dump() for c in round_criteria],
                "moderator_criteria_scores": [c.model_dump() for c in mod_criteria],
                "score_rationale": rationale,
                "builders": builder_records,
                "builder_rebuttals": rebuttal_record,
                "critics": critic_records,
                "filtered_objections": filtered_objections,
                "decisions": [d.model_dump() for d in final_decisions],
                "open_issues": [i.model_dump() for i in round_open_issues],
                "updated_idea": round_idea.model_dump(),
                "moderator": {"provider": mod_res.provider, "model": mod_res.model},
                "independent_judge": {
                    "provider": judge_provider,
                    "model": judge_model,
                    "ok": judge_ok,
                    "raw_score": raw_judge_score,
                    "score": score,
                    **round_judge.model_dump(),
                },
                "stop_reason": round_stop_reason,
            }
        )
        say(
            f"Round {round_no}: score {score:.1f}/100"
            + (f" (gain {gain * 100:+.1f}%)" if gain is not None else "")
            + (f", penalty -{total_penalty:.1f}" if total_penalty else "")
            + f", {len(objections)} objection(s), {len(round_open_issues)} open issue(s)."
        )
        if drop_note:
            say(drop_note)
        if round_stop_reason:
            say(f"Stopping: {round_stop_reason}")
        if stop_this_round:
            break

    # 5. Best version selected by the independent judge; its output is the final fresh-judge result.
    final_idea = best_idea
    final_idea_round = best_round or 1
    moderator_score = float(best_moderator_score if best_moderator_score is not None else 0.0)
    fresh = best_judge_output or FreshJudgeOutput(
        criteria_scores=[],
        verdict="unavailable",
        summary="Independent judge did not return a result.",
        remaining_risks=[],
    )
    fresh_score = float(best_score if best_score is not None else 0.0)
    say(
        f"Best version: round {final_idea_round} by independent judge score {fresh_score:.1f}/100 "
        f"(moderator self-score {moderator_score:.1f}/100)."
    )

    out_dir, ts = _resolve_output_dir(runs_dir, timestamp)
    payload: dict[str, Any] = {
        "timestamp": ts,
        "input": inp.model_dump(),
        "config": {
            "max_rounds": max_rounds,
            "stop_gain_threshold": float(limits.stop_gain_threshold),
            "max_tokens_per_call": int(limits.max_tokens_per_call),
            "max_calls_per_run": int(limits.max_calls_per_run),
            "max_json_retries": int(limits.max_json_retries),
        },
        "rounds": round_records,
        "rounds_run": len(round_records),
        "stop_reason": stop_reason,
        "final_idea": final_idea.model_dump(),
        "final_idea_round": final_idea_round,
        "fresh_judge": fresh.model_dump(),
        "fresh_judge_score": fresh_score,
        "final_raw_judge_score": best_raw_judge_score,
        "final_score_penalty": best_penalty,
        "final_judge_ok": best_judged,
        "final_judge_provider": best_judge_provider,
        "final_judge_model": best_judge_model,
        "final_contradictions": best_contradictions,
        "final_removed_unsupported_claims": best_removed_claims,
        "moderator_score": moderator_score,
        "moderator_raw_score": best_moderator_raw_score,
        "models_resolved": {r: {"provider": m.provider, "model": m.model} for r, m in resolved.items()},
        "models_used": {
            r: {"provider": m.provider, "model": m.model} for r, m in router.actual_models.items()
        },
        "scout": scout.model_dump(),
        "warnings": warnings,
        "calls_used": router.calls_used,
        "call_cap": router.max_calls,
        "call_log": router.call_log,
        "key_pool": pool.snapshot(),
    }
    paths = write_outputs(out_dir, payload)
    say(f"Wrote outputs to {out_dir}")

    return RunResult(
        out_dir=out_dir,
        final_path=paths["final"],
        debate_path=paths["debate"],
        scores_path=paths["scores"],
        final_score=fresh_score,
        moderator_score=moderator_score,
        rounds_run=len(round_records),
        stop_reason=stop_reason,
        calls_used=router.calls_used,
        scores=payload,
    )
