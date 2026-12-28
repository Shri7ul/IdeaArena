"""Render runs/<timestamp>/{final.md, debate.md, scores.json}."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LABELS: dict[str, dict[str, str]] = {
    "english": {
        "final_score": "Final score (fresh judge)",
        "moderator_score": "Moderator score (best round)",
        "fresh_judge_verdict": "Fresh judge verdict",
        "problem": "Problem",
        "solution": "Solution",
        "usp": "USP",
        "value_proposition": "Value proposition",
        "target_users": "Target users",
        "architecture": "Architecture",
        "tech_stack": "Tech stack",
        "mvp_scope": "MVP Scope",
        "pitch": "Pitch",
        "judge_qa": "Judge Q&A",
        "remaining_risks": "Remaining risks",
        "unverified": "Unverified claims / assumptions",
        "not_specified": "Not specified.",
        "none_listed": "None listed.",
        "not_evidenced": "Not evidenced in the idea — verify or add proof.",
        "debate_title": "IdeaArena Debate",
        "inputs": "Inputs",
        "theme": "Theme",
        "rules": "Rules",
        "criteria": "Judging criteria",
        "skills": "Team skills",
        "time_budget": "Time budget",
        "language": "Language",
        "rounds_run": "Rounds run",
        "final_idea_round": "Final idea (best version)",
        "stop_reason": "Stop reason",
        "calls_used": "Calls used",
        "models_used": "Models used",
        "role": "Role",
        "provider": "Provider",
        "model": "Model",
        "scout": "Scout",
        "scout_skipped": "Scout skipped",
        "no_scout_results": "No existing solutions found.",
        "round": "Round",
        "builders": "Builder proposals",
        "builder_rebuttals": "Builder rebuttals",
        "changes": "Changes",
        "critics": "Critic objections",
        "moderator_decisions": "Moderator decisions",
        "score": "Score",
        "open_issues": "Open issues",
        "accept": "accept",
        "reject": "reject",
        "resolved": "resolved",
        "still_open": "still open",
        "fix": "Fix",
        "fresh_judge": "Fresh judge (saw only the final idea and criteria)",
        "verdict": "Verdict",
        "summary": "Summary",
        "strengths": "Strengths",
        "weaknesses": "Weaknesses",
        "no_objections": "No objections.",
        "no_open_issues": "No open issues.",
        "no_judge_questions": "No judge questions were generated.",
        "evidence_to_collect": "Evidence to collect",
        "warnings": "Warnings",
        "builder_changes_none": "No changes listed.",
        "fallback_used": "fallback used",
        "independent_judge": "Independent judge",
        "moderator_self_score": "Moderator self-score",
        "score_penalty": "Score penalty",
        "raw_judge_score": "Raw judge score",
        "filtered_objections": "Rejected by grounding/dedupe filter",
        "rejected_because": "reason",
        "contradictions": "Contradiction checks",
        "no_contradictions": "No contradictions detected.",
        "removed_claims": "Removed unsupported numeric claims",
    },
    "banglish": {
        "final_score": "Shesh score (notun bicharok)",
        "moderator_score": "Moderator er score (best round)",
        "fresh_judge_verdict": "Notun bicharoker raay",
        "problem": "Problem (Somossa)",
        "solution": "Solution (Samadhan)",
        "usp": "USP (Alada bhab)",
        "value_proposition": "Value proposition (Keno manush use korbe)",
        "target_users": "Target users (Kar jonno)",
        "architecture": "Architecture (Kivabe kaj kore)",
        "tech_stack": "Tech stack (Ki diye banabo)",
        "mvp_scope": "MVP Scope (Ki ki banabo)",
        "pitch": "Pitch (Choto kotha)",
        "judge_qa": "Judge Q&A (Bicharoker proshno o uttor)",
        "remaining_risks": "Remaining risks (Baki risk)",
        "unverified": "Unverified claims / assumptions (Jachai kora hoyni)",
        "not_specified": "Ulta kora hoyni.",
        "none_listed": "Kichu nei.",
        "not_evidenced": "Idea te proman nei — jachai koren ba proman joman.",
        "debate_title": "IdeaArena Torko",
        "inputs": "Input",
        "theme": "Theme (Bishoy)",
        "rules": "Rules (Niyom)",
        "criteria": "Judging criteria (Bicharer man)",
        "skills": "Team skills (Doler skill)",
        "time_budget": "Time budget (Somoy)",
        "language": "Bhasha",
        "rounds_run": "Koyta round",
        "final_idea_round": "Sesh idea (best version)",
        "stop_reason": "Thamar karon",
        "calls_used": "Koyta call",
        "models_used": "Kon model kotha boleche",
        "role": "Role",
        "provider": "Provider",
        "model": "Model",
        "scout": "Scout (Purber solution khunja)",
        "scout_skipped": "Scout bad",
        "no_scout_results": "Purber kono solution pawa jayni.",
        "round": "Round",
        "builders": "Builder proposals (Prostabs)",
        "builder_rebuttals": "Builder rebuttals (Uttor)",
        "changes": "Changes (Ki badleche)",
        "critics": "Critic objections (Apeti)",
        "moderator_decisions": "Moderator decisions (Moderator er raay)",
        "score": "Score (Number)",
        "open_issues": "Open issues (Baki somossa)",
        "accept": "accept (mana)",
        "reject": "reject (na)",
        "resolved": "resolved (thik hoyeche)",
        "still_open": "still open (baki ache)",
        "fix": "Fix (Ki kore thik hobe)",
        "fresh_judge": "Fresh judge (shudhu shesh idea o criteria dekheche)",
        "verdict": "Verdict (Raay)",
        "summary": "Summary (Saron)",
        "strengths": "Strengths (Bhalo dike)",
        "weaknesses": "Weaknesses (Durbalota)",
        "no_objections": "Kono apeti nei.",
        "no_open_issues": "Kono open issue nei.",
        "no_judge_questions": "Kono judge proshno toiri hoyni.",
        "evidence_to_collect": "Ki proman joman korben",
        "warnings": "Warning",
        "builder_changes_none": "Kono change lekha hoyni.",
        "fallback_used": "fallback use hoyeche",
        "independent_judge": "Swadhin bicharok",
        "moderator_self_score": "Moderator er nijer score",
        "score_penalty": "Score penalty",
        "raw_judge_score": "Judge er raw score",
        "filtered_objections": "Filter e bad apeti",
        "rejected_because": "karon",
        "contradictions": "Contradiction check",
        "no_contradictions": "Kono contradiction pawa jayni.",
        "removed_claims": "Beyapok number bad deya hoyeche",
    },
}


def labels_for(lang: str) -> dict[str, str]:
    return LABELS.get(lang, LABELS["english"])


def _clean(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        text = _clean(item)
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _bullets(items: list[str], fallback: str) -> list[str]:
    clean = [_clean(i) for i in (items or []) if _clean(i)]
    if not clean:
        return [f"- {fallback}"]
    return [f"- {i}" for i in clean]


def render_final_md(payload: dict[str, Any]) -> str:
    inp = payload["input"]
    L = labels_for(inp.get("lang", "english"))
    idea = payload["final_idea"]
    fresh = payload["fresh_judge"]

    lines: list[str] = []
    title = _clean(idea.get("title")) or "Untitled idea"
    lines.append(f"# {title}")
    one_liner = _clean(idea.get("one_liner"))
    if one_liner:
        lines.append(f"> {one_liner}")
    lines.append("")
    verdict = _clean(fresh.get("verdict")) or "n/a"
    lines.append(
        f"**{L['final_score']}:** {payload['fresh_judge_score']:.1f}/100  ·  "
        f"**{L['moderator_score']}:** {payload['moderator_score']:.1f}/100  ·  "
        f"**{L['fresh_judge_verdict']}:** {verdict}"
    )
    penalty = float(payload.get("final_score_penalty") or 0.0)
    if penalty > 0:
        raw = payload.get("final_raw_judge_score")
        raw_text = f" (raw {float(raw):.1f})" if raw is not None else ""
        lines.append(f"**{L['score_penalty']}:** -{penalty:.1f}{raw_text}")
    lines.append("")

    def section(heading: str, body: list[str]) -> None:
        lines.append(f"## {heading}")
        lines.extend(body)
        lines.append("")

    section(L["problem"], [_clean(idea.get("problem")) or L["not_specified"]])
    section(L["solution"], [_clean(idea.get("solution")) or L["not_specified"]])

    usp_lines = [_clean(idea.get("usp")) or L["not_specified"]]
    vp = _clean(idea.get("value_proposition"))
    if vp and vp != _clean(idea.get("usp")):
        usp_lines.extend(["", f"**{L['value_proposition']}:** {vp}"])
    section(L["usp"], usp_lines)

    section(L["target_users"], _bullets(idea.get("target_users", []), L["not_specified"]))
    section(L["architecture"], [_clean(idea.get("architecture")) or L["not_specified"]])
    section(L["tech_stack"], _bullets(idea.get("tech_stack", []), L["not_specified"]))
    section(L["mvp_scope"], _bullets(idea.get("mvp_scope", []), L["not_specified"]))
    section(L["pitch"], [_clean(idea.get("pitch")) or L["not_specified"]])

    qa_lines: list[str] = []
    for i, qa in enumerate(fresh.get("judge_qa") or [], 1):
        q = _clean(qa.get("question"))
        a = _clean(qa.get("answer"))
        if not q:
            continue
        qa_lines.append(f"### Q{i}: {q}")
        qa_lines.append(f"**A:** {a or L['not_specified']}")
        evidence = qa.get("evidence_to_collect") or []
        if isinstance(evidence, str):
            evidence = [evidence]
        evidence = [_clean(item) for item in evidence if _clean(item)]
        if evidence:
            qa_lines.append(f"- **{L['evidence_to_collect']}:** " + "; ".join(evidence))
        if qa.get("evidence_in_idea") is False:
            qa_lines.append(f"_{L['not_evidenced']}_")
        qa_lines.append("")
    if not qa_lines:
        qa_lines = [L["no_judge_questions"]]
    section(L["judge_qa"], qa_lines)

    risks = _dedupe(list(fresh.get("remaining_risks") or []) + list(idea.get("risks") or []))
    section(L["remaining_risks"], _bullets(risks, L["none_listed"]))
    section(L["unverified"], _bullets(idea.get("unverified_claims", []), L["none_listed"]))

    contradictions = payload.get("final_contradictions") or []
    contradiction_lines = _bullets(
        [_clean(c.get("reason")) for c in contradictions if _clean(c.get("reason"))],
        L["no_contradictions"],
    )
    section(L["contradictions"], contradiction_lines)

    return "\n".join(lines).rstrip() + "\n"


def _criteria_inline(criteria_scores: list[dict[str, Any]]) -> str:
    parts = []
    for c in criteria_scores or []:
        name = _clean(c.get("criterion"))
        score = c.get("score", 0)
        parts.append(f"{name}: {score}")
    return "; ".join(parts)


def render_debate_md(payload: dict[str, Any]) -> str:
    inp = payload["input"]
    L = labels_for(inp.get("lang", "english"))
    cfg = payload["config"]
    lines: list[str] = []
    lines.append(f"# {L['debate_title']} — {payload['timestamp']}")
    lines.append("")
    lines.append(f"## {L['inputs']}")
    lines.append(f"- **{L['theme']}:** {_clean(inp.get('theme')) or 'n/a'}")
    lines.append(f"- **{L['rules']}:** {_clean(inp.get('rules')) or 'n/a'}")
    lines.append(f"- **{L['criteria']}:** {_clean(inp.get('criteria')) or 'n/a'}")
    lines.append(f"- **{L['skills']}:** {_clean(inp.get('skills')) or 'n/a'}")
    lines.append(f"- **{L['time_budget']}:** {_clean(inp.get('time_budget')) or 'n/a'}")
    lines.append(f"- **{L['language']}:** {inp.get('lang')}")
    lines.append(
        f"- **{L['rounds_run']}:** {payload['rounds_run']} / {cfg['max_rounds']} "
        f"({L['stop_reason']}: {payload['stop_reason']})"
    )
    lines.append(f"- **{L['calls_used']}:** {payload['calls_used']} / {payload['call_cap']}")
    if payload.get("final_idea_round"):
        lines.append(
            f"- **{L['final_idea_round']}:** round {payload['final_idea_round']} "
            f"({payload['moderator_score']:.1f}/100)"
        )
    lines.append("")

    lines.append(f"## {L['models_used']}")
    lines.append(f"| {L['role']} | {L['provider']} | {L['model']} |")
    lines.append("|---|---|---|")
    resolved = payload["models_resolved"]
    used = payload["models_used"]
    for role, choice in resolved.items():
        actual = used.get(role)
        model_cell = f"`{choice['model']}`"
        if actual and (actual["provider"] != choice["provider"] or actual["model"] != choice["model"]):
            model_cell += f" ({L['fallback_used']}: `{actual['provider']}/{actual['model']}`)"
        lines.append(f"| {role} | {choice['provider']} | {model_cell} |")
    lines.append("")

    lines.append(f"## {L['scout']}")
    scout = payload["scout"]
    if not scout.get("used"):
        lines.append(f"- **{L['scout_skipped']}:** {_clean(scout.get('skipped_reason')) or 'n/a'}")
    elif not scout.get("results"):
        lines.append(f"- {L['no_scout_results']}")
    else:
        for i, item in enumerate(scout["results"], 1):
            title = _clean(item.get("title")) or "result"
            url = _clean(item.get("url"))
            snippet = _clean(item.get("snippet"))
            link = f"[{title}]({url})" if url else title
            lines.append(f"{i}. {link} — {snippet}")
    lines.append("")

    for rec in payload["rounds"]:
        lines.append(f"## {L['round']} {rec['round']}")
        lines.append(
            f"**{L['score']}:** {rec['score']:.2f}/100"
            + (f" — {_criteria_inline(rec.get('criteria_scores', []))}" if rec.get("criteria_scores") else "")
        )
        if rec.get("moderator_score") is not None:
            mod_line = f"- **{L['moderator_self_score']}:** {rec['moderator_score']:.2f}/100"
            if rec.get("moderator_raw_score") is not None and abs(rec["moderator_raw_score"] - rec["moderator_score"]) > 1e-9:
                mod_line += f" (raw {rec['moderator_raw_score']:.2f})"
            lines.append(mod_line)
        if rec.get("score_penalty"):
            raw = rec.get("raw_judge_score")
            raw_text = f" (raw judge {raw:.2f})" if raw is not None else ""
            lines.append(f"- **{L['score_penalty']}:** -{rec['score_penalty']:.2f}{raw_text}")
        if rec.get("gain") is not None:
            lines.append(f"- Score gain vs previous best: {rec['gain'] * 100:.1f}%")
        if _clean(rec.get("score_drop_note")):
            lines.append(f"- {_clean(rec.get('score_drop_note'))}")
        if _clean(rec.get("score_rationale")):
            lines.append(f"- Rationale: {_clean(rec.get('score_rationale'))}")
        lines.append("")

        lines.append(f"### {L['builders']}")
        for b in rec.get("builders", []):
            lines.append(f"#### {b['role']} — `{b['provider']}/{b['model']}`")
            changes = _dedupe(b.get("changes", []))
            if changes:
                lines.extend([f"- {c}" for c in changes])
            else:
                lines.append(f"- {L['builder_changes_none']}")
            if b.get("unverified_claims"):
                lines.append(f"- {L['unverified']}: " + "; ".join(_dedupe(b["unverified_claims"])))
            lines.append("")

        rebuttal = rec.get("builder_rebuttals") or {}
        if rebuttal.get("rebuttals") or rebuttal.get("core_features_to_keep"):
            lines.append(f"### {L['builder_rebuttals']}")
            for r in rebuttal.get("rebuttals", []):
                keep = "keep" if r.get("keep_core_feature", True) else "cut"
                lines.append(
                    f"- `{_clean(r.get('objection_id'))}` ({keep}): {_clean(r.get('response'))}"
                    + (
                        f" — approach: {_clean(r.get('feasible_approach'))}"
                        if _clean(r.get("feasible_approach"))
                        else ""
                    )
                )
            if rebuttal.get("core_features_to_keep"):
                lines.append(
                    "- Core features to keep: "
                    + "; ".join(_clean(x) for x in rebuttal["core_features_to_keep"])
                )
            lines.append("")

        lines.append(f"### {L['critics']}")
        any_objection = False
        for c in rec.get("critics", []):
            lines.append(f"#### {c['role']} — `{c['provider']}/{c['model']}`")
            if _clean(c.get("verdict")):
                lines.append(f"- **{L['verdict']}:** {_clean(c.get('verdict'))}")
            objections = c.get("objections") or []
            if not objections:
                lines.append(f"- {L['no_objections']}")
            for obj in objections:
                any_objection = True
                target = f" ({_clean(obj.get('target'))})" if _clean(obj.get("target")) else ""
                lines.append(
                    f"- **[{obj.get('severity', 'medium')}]** `{obj.get('id', '')}`{target}: {_clean(obj.get('reason'))}"
                )
                lines.append(f"  - **{L['fix']}:** {_clean(obj.get('fix'))}")
            rejected = c.get("rejected_objections") or []
            if rejected:
                lines.append(f"- **{L['filtered_objections']}:**")
                for rej in rejected:
                    lines.append(
                        f"  - **[{rej.get('severity', 'medium')}]** {_clean(rej.get('reason'))} — "
                        f"{L['rejected_because']}: {_clean(rej.get('rejection_reason'))}"
                    )
            lines.append("")
        if not any_objection and not rec.get("critics"):
            lines.append(f"- {L['no_objections']}")
            lines.append("")

        lines.append(f"### {L['moderator_decisions']}")
        for d in rec.get("decisions", []):
            state = L["resolved"] if d.get("resolved") else L["still_open"]
            decision = d.get("decision")
            label = L["accept"] if decision == "accept" else L["reject"]
            lines.append(
                f"- `{d.get('objection_id')}` — **{label}** ({state}): {_clean(d.get('reason'))}"
            )
        if not rec.get("decisions"):
            lines.append(f"- {L['none_listed']}")
        issues = rec.get("open_issues") or []
        lines.append("")
        lines.append(f"**{L['open_issues']}:**")
        if issues:
            for i in issues:
                lines.append(
                    f"- `{i.get('id')}` **[{i.get('severity')}]** ({i.get('source')}): "
                    f"{_clean(i.get('reason'))} → **{L['fix']}:** {_clean(i.get('fix'))}"
                )
        else:
            lines.append(f"- {L['no_open_issues']}")
        removed = rec.get("removed_unsupported_claims") or []
        if removed:
            lines.append("")
            lines.append(
                f"**{L['removed_claims']}:** "
                + "; ".join(_clean(c.get("text")) for c in removed if _clean(c.get("text")))
            )
        lines.append("")
        lines.append(f"**{L['contradictions']}:**")
        contradictions = rec.get("contradictions") or []
        if contradictions:
            for contradiction in contradictions:
                lines.append(
                    f"- **[{contradiction.get('severity', 'high')}]** {_clean(contradiction.get('reason'))} "
                    f"→ **{L['fix']}:** {_clean(contradiction.get('fix'))}"
                )
        else:
            lines.append(f"- {L['no_contradictions']}")
        judge = rec.get("independent_judge") or {}
        if judge:
            lines.append("")
            lines.append(
                f"**{L['independent_judge']}:** {_clean(judge.get('verdict')) or 'n/a'} — "
                f"{_clean(judge.get('summary'))}"
            )
        if _clean(rec.get("stop_reason")):
            lines.append("")
            lines.append(f"**{L['stop_reason']}:** {_clean(rec.get('stop_reason'))}")
        lines.append("")

    fresh = payload["fresh_judge"]
    lines.append(f"## {L['fresh_judge']}")
    lines.append(f"- **{L['verdict']}:** {_clean(fresh.get('verdict')) or 'n/a'}")
    if _clean(fresh.get("summary")):
        lines.append(f"- **{L['summary']}:** {_clean(fresh.get('summary'))}")
    if fresh.get("criteria_scores"):
        lines.append(
            f"- **{L['score']}:** {payload['fresh_judge_score']:.2f}/100 — "
            f"{_criteria_inline(fresh.get('criteria_scores', []))}"
        )
    if fresh.get("strengths"):
        lines.append(f"- **{L['strengths']}:** " + "; ".join(_dedupe(fresh["strengths"])))
    if fresh.get("weaknesses"):
        lines.append(f"- **{L['weaknesses']}:** " + "; ".join(_dedupe(fresh["weaknesses"])))
    if fresh.get("remaining_risks"):
        lines.append(f"- **{L['remaining_risks']}:** " + "; ".join(_dedupe(fresh["remaining_risks"])))
    lines.append("")

    if payload.get("warnings"):
        lines.append(f"## {L['warnings']}")
        for w in payload["warnings"]:
            lines.append(f"- {_clean(w)}")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def build_scores(payload: dict[str, Any]) -> dict[str, Any]:
    inp = payload["input"]
    cfg = payload["config"]
    return {
        "meta": {
            "timestamp": payload["timestamp"],
            "lang": inp.get("lang"),
            "inputs": inp,
            "rounds_run": payload["rounds_run"],
            "max_rounds": cfg["max_rounds"],
            "final_idea_round": payload.get("final_idea_round"),
            "stop_reason": payload["stop_reason"],
            "stop_gain_threshold": cfg["stop_gain_threshold"],
            "calls_used": payload["calls_used"],
            "call_cap": payload["call_cap"],
            "max_tokens_per_call": cfg["max_tokens_per_call"],
            "warnings": payload.get("warnings", []),
        },
        "models": payload["models_resolved"],
        "models_used": payload["models_used"],
        "scout": payload["scout"],
        "rounds": payload["rounds"],
        "final_score": {
            "fresh_judge": payload["fresh_judge_score"],
            "moderator": payload["moderator_score"],
            "raw_judge": payload.get("final_raw_judge_score"),
            "penalty": payload.get("final_score_penalty", 0.0),
            "source": "independent_judge" if payload.get("final_judge_ok") else "moderator_fallback",
            "verdict": payload["fresh_judge"].get("verdict", ""),
        },
        "fresh_judge": payload["fresh_judge"],
        "final_idea": payload["final_idea"],
        "final_idea_round": payload.get("final_idea_round"),
        "final_contradictions": payload.get("final_contradictions", []),
        "final_removed_unsupported_claims": payload.get("final_removed_unsupported_claims", []),
        "call_log": payload.get("call_log", []),
        "key_pool": payload.get("key_pool", {}),
    }


def write_outputs(out_dir: Path, payload: dict[str, Any]) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    final_path = out_dir / "final.md"
    debate_path = out_dir / "debate.md"
    scores_path = out_dir / "scores.json"
    final_path.write_text(render_final_md(payload), encoding="utf-8")
    debate_path.write_text(render_debate_md(payload), encoding="utf-8")
    scores_path.write_text(
        json.dumps(build_scores(payload), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return {"final": final_path, "debate": debate_path, "scores": scores_path}
