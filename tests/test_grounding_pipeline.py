"""Integration tests for critic filtering, numeric grounding, independent judging, and contradictions."""

from __future__ import annotations

import json

from conftest import FakeArena, fake_models_get, make_router_config, ok_json
from ideaarena.keys import KeyPool
from ideaarena.models import RunInput
from ideaarena.pipeline import run_pipeline


def _run(
    tmp_path,
    arena,
    *,
    inp=None,
    cfg=None,
    keys=None,
    tavily_keys=None,
    http_post=None,
    timestamp="20260101-000000",
    http_get=fake_models_get,
):
    cfg = cfg or make_router_config()
    keys = keys or {"groq": ["g1", "g2"], "openrouter": ["o1", "o2"]}
    pool = KeyPool(keys)
    inp = inp or RunInput(
        idea="A student hackathon idea about study planning",
        theme="education",
        rules="48h hackathon, solo or team of 3",
        criteria="Impact 40%, Feasibility 60%",
        skills="Python, web",
        time_budget="36 hours",
        lang="english",
    )
    notes: list[str] = []
    result = run_pipeline(
        inp,
        cfg,
        pool,
        runs_dir=tmp_path,
        completion_fn=arena,
        http_get=http_get,
        http_post=http_post,
        tavily_keys=[] if tavily_keys is None else tavily_keys,
        notify=notes.append,
        timestamp=timestamp,
    )
    return result, notes


def _joined(call) -> str:
    return "\n".join(str(m.get("content", "")) for m in call["messages"])


def _calls(arena, role: str):
    return [c for c in arena.calls if c["role"] == role]


def test_critics_reject_absent_quotes_unsupported_numbers_and_duplicates(tmp_path):
    class FilteringCriticArena(FakeArena):
        def __call__(self, **kwargs):
            resp = super().__call__(**kwargs)
            system = kwargs["messages"][0]["content"]
            data = json.loads(resp["choices"][0]["message"]["content"])
            if "harsh rejecting judge" in system:
                if self.counts["critic_judge"] == 1:
                    data["objections"] = [
                        {
                            "severity": "high",
                            "reason": "The idea claims 'dispute reduction 70%' but that figure is unsupported.",
                            "fix": "Remove the figure.",
                            "target": "problem",
                        },
                        {
                            "severity": "high",
                            "reason": "The idea needs 70% fewer disputes to be viable.",
                            "fix": "Validate demand.",
                            "target": "problem",
                        },
                        {
                            "severity": "high",
                            "reason": "Problem framing lacks a concrete garage workflow.",
                            "fix": "Add the daily workflow.",
                            "target": "problem",
                        },
                    ]
                else:
                    data["objections"] = [
                        {
                            "severity": "high",
                            "reason": "Problem framing lacks a concrete garage workflow.",
                            "fix": "Add the daily workflow.",
                            "target": "problem",
                        },
                        {
                            "severity": "medium",
                            "reason": "Pitch does not name the first pilot user.",
                            "fix": "Name a pilot user.",
                            "target": "pitch",
                        },
                    ]
                return ok_json(data)
            if "this already exists" in system and self.counts["critic_existing"] == 1:
                data["objections"] = [
                    {
                        "severity": "medium",
                        "reason": "Problem framing lacks a concrete garage workflow.",
                        "fix": "Add the daily workflow.",
                        "target": "problem",
                    }
                ]
                return ok_json(data)
            return resp

    arena = FilteringCriticArena(scores=[70.0, 72.0])
    result, _ = _run(tmp_path, arena)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1, r2 = scores["rounds"]

    judge_r1 = r1["critics"][0]
    assert [o["id"] for o in judge_r1["objections"]] == ["r1-judge-3"]
    rejected = judge_r1["rejected_objections"]
    assert len(rejected) == 2
    assert "quotes text absent from current idea: 'dispute reduction 70%'" in rejected[0]["rejection_reason"]
    assert "unsupported number" in rejected[1]["rejection_reason"] and "70%" in rejected[1]["rejection_reason"]

    existing_r1 = r1["critics"][2]
    assert existing_r1["objections"] == []
    assert "near-duplicate of r1-judge-3" in existing_r1["rejected_objections"][0]["rejection_reason"]
    assert len(r1["filtered_objections"]) == 3

    # The moderator never sees the rejected stale/unsupported/duplicate objections.
    mod_r1 = _joined(_calls(arena, "moderator")[0])
    assert "70%" not in mod_r1 and "dispute reduction" not in mod_r1
    assert mod_r1.count("Problem framing lacks a concrete garage workflow") == 1

    # Round 2's repeated round-1 objection is rejected across rounds; a new one survives.
    judge_r2 = r2["critics"][0]
    assert [o["id"] for o in judge_r2["objections"]] == ["r2-judge-2"]
    assert "near-duplicate of r1-judge-3" in judge_r2["rejected_objections"][0]["rejection_reason"]
    assert "Pitch does not name the first pilot user." in judge_r2["objections"][0]["reason"]

    debate = result.debate_path.read_text(encoding="utf-8")
    assert "Rejected by grounding/dedupe filter" in debate
    assert "quotes text absent from current idea" in debate


def test_critic_filter_keeps_paraphrases_and_criteria_percent_but_drops_stale_claims(tmp_path):
    class RelaxedFilterArena(FakeArena):
        def __call__(self, **kwargs):
            resp = super().__call__(**kwargs)
            model = kwargs["model"]
            system = kwargs["messages"][0]["content"]
            if "builder-user-m" in model and self.counts["builder_user_value"] == 1:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["problem"] = (
                    "Garage owners and drivers use a paper khata for daily rent and payment records."
                )
                data["solution"] = "A web dashboard designed for low-end phones with Bangla labels."
                return ok_json(data)
            if "harsh rejecting judge" in system and self.counts["critic_judge"] == 1:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["objections"] = [
                    {
                        "severity": "high",
                        "reason": "The 'daily rent record' lacks a concrete garage workflow.",
                        "fix": "Add the daily workflow.",
                        "target": "problem",
                    },
                    {
                        "severity": "high",
                        "reason": "Problem relevance 30% is weak; the problem statement is generic.",
                        "fix": "Add one concrete garage dispute scenario.",
                        "target": "problem",
                    },
                    {
                        "severity": "medium",
                        "reason": "The pitch is generic and does not show a demo.",
                        "fix": "Record a 2-minute video of the daily rent entry flow.",
                        "target": "pitch",
                    },
                    {
                        "severity": "high",
                        "reason": "The idea claims 'dispute reduction 70%' without proof.",
                        "fix": "Remove the figure.",
                        "target": "problem",
                    },
                    {
                        "severity": "high",
                        "reason": "Adoption must reach 70% to be viable.",
                        "fix": "Validate demand.",
                        "target": "problem",
                    },
                ]
                return ok_json(data)
            return resp

    inp = RunInput(
        idea="A ledger for rickshaw garages and drivers",
        theme="Tech for the informal economy in Bangladesh",
        rules="3-member student team, working prototype required, must be usable on low-end phones",
        criteria="problem relevance 30, innovation 20, feasibility 25, impact 15, presentation 10",
        skills="Python, web, basic ML, ESP32",
        time_budget="2 weeks",
        lang="banglish",
    )
    arena = RelaxedFilterArena(scores=[75.0], judge_scores=[75.0])
    cfg = make_router_config(max_rounds=1)
    result, _ = _run(tmp_path, arena, inp=inp, cfg=cfg)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1 = scores["rounds"][0]

    judge = r1["critics"][0]
    assert [o["id"] for o in judge["objections"]] == ["r1-judge-1", "r1-judge-2", "r1-judge-3"]
    reasons = [o["rejection_reason"] for o in judge["rejected_objections"]]
    assert len(reasons) == 2
    assert "quotes text absent" in reasons[0] and "dispute reduction 70%" in reasons[0]
    assert "unsupported number" in reasons[1] and "70%" in reasons[1]
    assert len(r1["filtered_objections"]) == 2

    mod_prompt = _joined(_calls(arena, "moderator")[0])
    assert "daily rent record" in mod_prompt
    assert "Problem relevance 30%" in mod_prompt
    assert "2-minute video" in mod_prompt
    assert "dispute reduction 70%" not in mod_prompt
    assert "Adoption must reach 70%" not in mod_prompt


def test_unsupported_moderator_numbers_are_removed_penalized_and_not_best(tmp_path):
    class NumberArena(FakeArena):
        def __call__(self, **kwargs):
            resp = super().__call__(**kwargs)
            system = kwargs["messages"][0]["content"]
            if "impartial moderator" in system and self.counts["moderator"] == 1:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["updated_idea"]["problem"] = "Manual khata loses records; 70% disputes happen daily."
                data["updated_idea"]["value_proposition"] = (
                    "E system diye garage owner ra 100% rent record retention pabe, ar dispute time "
                    "30 minute theke 5 minute e kome jabe."
                )
                for criterion in data["criteria_scores"]:
                    criterion["score"] = 90
                data["score_rationale"] = "100% retention and 30 minute to 5 minute improvement."
                return ok_json(data)
            return resp

    # Moderator self-scores favor round 1 (90 vs 70); independent judge favors round 2 (85 vs 70).
    arena = NumberArena(scores=[90.0, 70.0], judge_scores=[70.0, 85.0])
    cfg = make_router_config(max_rounds=2)
    result, _ = _run(tmp_path, arena, cfg=cfg)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1, r2 = scores["rounds"]

    assert r1["raw_judge_score"] == 70.0
    assert r1["unsupported_claim_penalty"] == 20.0  # capped: 4 removed claims * 5
    assert r1["score_penalty"] == 20.0
    assert r1["score"] == 50.0
    assert r1["moderator_raw_score"] == 90.0
    assert r1["moderator_score"] == 70.0
    assert any(i["id"] == "r1-unsupported-numbers" for i in r1["open_issues"])

    removed_numbers = {n for c in r1["removed_unsupported_claims"] for n in c["numbers"]}
    assert {"100%", "30 minute", "5 minute", "70%"} <= removed_numbers
    r1_idea = r1["updated_idea"]
    assert "100%" not in json.dumps(r1_idea)
    assert "30 minute" not in json.dumps(r1_idea) and "5 minute" not in json.dumps(r1_idea)
    assert "70%" not in json.dumps(r1_idea)
    assert r1_idea["value_proposition"] == "Value R1"  # safe candidate fallback
    assert r1_idea["problem"] == "Manual khata loses records."

    # Independent judge sees the sanitized idea, never the removed numbers.
    judge_r1 = _joined(_calls(arena, "fresh_judge")[0])
    for bad in ("100%", "30 minute", "5 minute", "70%"):
        assert bad not in judge_r1
    assert "Manual khata loses records." in judge_r1 and "Value R1" in judge_r1

    # Best version is round 2 by independent judge, even though moderator self-score preferred round 1.
    assert r2["raw_judge_score"] == 85.0 and r2["score"] == 85.0 and r2["score_penalty"] == 0.0
    assert scores["final_idea_round"] == 2
    assert scores["final_idea"]["title"] == "Final Title R2"
    assert scores["final_score"]["source"] == "independent_judge"
    assert scores["final_score"]["fresh_judge"] == 85.0
    assert scores["final_score"]["moderator"] == 70.0
    assert result.final_score == 85.0

    final = result.final_path.read_text(encoding="utf-8")
    for bad in ("100%", "30 minute", "5 minute", "70%"):
        assert bad not in final
    debate = result.debate_path.read_text(encoding="utf-8")
    assert "Removed unsupported numeric claims" in debate
    assert "Score penalty" in debate


def test_independent_judge_score_uses_weights_parsed_from_criteria(tmp_path):
    class WeightedJudgeArena(FakeArena):
        def __call__(self, **kwargs):
            resp = super().__call__(**kwargs)
            system = kwargs["messages"][0]["content"]
            if "fresh judge for a hackathon preliminary round" in system:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["criteria_scores"] = [
                    {"criterion": "problem_relevance", "score": 78, "weight": 1.0, "reason": "r"},
                    {"criterion": "Innovation", "score": 65, "weight": 1.0, "reason": "r"},
                    {"criterion": "feasibility", "score": 72, "weight": 1.0, "reason": "r"},
                    {"criterion": "Impact", "score": 70, "weight": 1.0, "reason": "r"},
                    {"criterion": "presentation", "score": 68, "weight": 1.0, "reason": "r"},
                ]
                return ok_json(data)
            return resp

    inp = RunInput(
        idea="A Bangla SMS/app system for rickshaw garages and drivers",
        theme="Tech for the informal economy in Bangladesh",
        rules="3-member student team, working prototype required, must be usable on low-end phones",
        criteria="problem relevance 30, innovation 20, feasibility 25, impact 15, presentation 10",
        skills="Python, web, basic ML, ESP32",
        time_budget="2 weeks",
        lang="banglish",
    )
    arena = WeightedJudgeArena(scores=[60.0], judge_scores=[60.0])
    cfg = make_router_config(max_rounds=1)
    result, _ = _run(tmp_path, arena, inp=inp, cfg=cfg)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1 = scores["rounds"][0]

    assert r1["raw_judge_score"] == 71.7
    assert r1["score"] == 71.7
    assert result.final_score == 71.7
    assert [c["weight"] for c in r1["criteria_scores"]] == [30.0, 20.0, 25.0, 15.0, 10.0]
    assert [c["criterion"] for c in r1["criteria_scores"]][0] == "problem_relevance"


def test_builders_answer_infeasibility_objection_before_moderator_cuts_core_feature(tmp_path):
    class RebuttalArena(FakeArena):
        def __call__(self, **kwargs):
            resp = super().__call__(**kwargs)
            system = kwargs["messages"][0]["content"]
            if "technical-loophole skeptic" in system and self.counts["critic_loopholes"] == 1:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["objections"] = [
                    {
                        "severity": "high",
                        "reason": "ML risk scoring for drivers is infeasible for a 2-week student team; remove it.",
                        "fix": "Cut ML risk scoring from the MVP.",
                        "target": "mvp_scope",
                    }
                ]
                return ok_json(data)
            if "answering critic objections BEFORE" in system:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["rebuttals"] = [
                    {
                        "objection_id": "r1-loopholes-1",
                        "response": "Feasible with a pretrained model; keep the core ML risk scoring feature.",
                        "feasible_approach": "Use a pretrained scikit-learn model or hosted API.",
                        "keep_core_feature": True,
                    }
                ]
                data["core_features_to_keep"] = ["ML risk scoring for drivers"]
                return ok_json(data)
            return resp

    inp = RunInput(
        idea=(
            "A Bangla SMS/app system for rickshaw garages with ML risk scoring for drivers "
            "to predict late rent."
        ),
        theme="Tech for the informal economy in Bangladesh",
        rules="3-member student team, working prototype required, must be usable on low-end phones",
        criteria="problem relevance 30, innovation 20, feasibility 25, impact 15, presentation 10",
        skills="Python, web, basic ML, ESP32",
        time_budget="2 weeks",
        lang="banglish",
    )
    arena = RebuttalArena(scores=[75.0], judge_scores=[75.0])
    cfg = make_router_config(max_rounds=1)
    result, _ = _run(tmp_path, arena, inp=inp, cfg=cfg)

    rebuttal_calls = _calls(arena, "builder_rebuttal")
    moderator_calls = _calls(arena, "moderator")
    assert len(rebuttal_calls) == 1
    rebuttal_prompt = _joined(rebuttal_calls[0])
    assert "ML risk scoring for drivers" in rebuttal_prompt
    assert "r1-loopholes-1" in rebuttal_prompt
    assert "pretrained models" in rebuttal_prompt

    # Rebuttal happens before the moderator rules on the objection.
    roles = [c["role"] for c in arena.calls]
    assert roles.index("builder_rebuttal") < roles.index("moderator")

    mod_prompt = _joined(moderator_calls[0])
    assert "USER'S ORIGINAL IDEA" in mod_prompt
    assert "Use a pretrained scikit-learn model or hosted API." in mod_prompt
    assert "ML risk scoring for drivers" in mod_prompt
    assert "Before removing any core feature" in mod_prompt

    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1 = scores["rounds"][0]
    assert r1["builder_rebuttals"]["rebuttals"][0]["objection_id"] == "r1-loopholes-1"
    assert "pretrained model" in r1["builder_rebuttals"]["rebuttals"][0]["response"]
    assert r1["builder_rebuttals"]["core_features_to_keep"] == ["ML risk scoring for drivers"]
    debate = result.debate_path.read_text(encoding="utf-8")
    assert "Builder rebuttals" in debate
    assert "pretrained scikit-learn model" in debate


def test_contradictions_are_detected_in_merged_idea_and_carried_to_next_round(tmp_path):
    class ContradictionArena(FakeArena):
        def __call__(self, **kwargs):
            resp = super().__call__(**kwargs)
            system = kwargs["messages"][0]["content"]
            if "impartial moderator" in system and self.counts["moderator"] == 1:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["updated_idea"].update(
                    {
                        "problem": "Rickshaw garage owners and drivers dispute daily rent.",
                        "solution": "Garage owner and driver share one ledger stored in localStorage.",
                        "usp": "Shared record for both sides.",
                        "target_users": ["Rickshaw garage owner", "Rickshaw driver"],
                        "architecture": "Offline-first PWA using localStorage only; no backend required.",
                        "mvp_scope": [
                            "English UI for garage owner and driver",
                            "Shared ledger view using localStorage",
                        ],
                        "tech_stack": ["HTML", "JavaScript", "localStorage"],
                    }
                )
                return ok_json(data)
            return resp

    inp = RunInput(
        idea="A ledger for rickshaw garages and drivers",
        theme="Tech for the informal economy in Bangladesh",
        rules="3-member student team, working prototype required, must be usable on low-end phones",
        criteria="problem relevance 30, innovation 20, feasibility 25, impact 15, presentation 10",
        skills="Python, web, basic ML, ESP32",
        time_budget="2 weeks",
        lang="banglish",
    )
    arena = ContradictionArena(scores=[80.0, 80.0], judge_scores=[80.0, 80.0])
    cfg = make_router_config(max_rounds=2)
    result, _ = _run(tmp_path, arena, inp=inp, cfg=cfg)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1, r2 = scores["rounds"]

    keys = {c["key"] for c in r1["contradictions"]}
    assert keys == {"shared-record-localstorage", "english-ui-low-literacy"}
    assert r1["contradiction_penalty"] == 10.0
    assert r1["score"] == 70.0
    assert r1["moderator_score"] == 70.0
    issue_ids = {i["id"] for i in r1["open_issues"]}
    assert "r1-contradiction-shared-record-localstorage" in issue_ids
    assert "r1-contradiction-english-ui-low-literacy" in issue_ids

    # Round 2 builders see the contradiction issues and fix them in the next merged idea.
    round2_builder = _joined(_calls(arena, "builder_user_value")[1])
    assert "r1-contradiction-shared-record-localstorage" in round2_builder
    assert "r1-contradiction-english-ui-low-literacy" in round2_builder
    assert r2["contradictions"] == []
    assert r2["score"] == 80.0
    assert scores["final_idea_round"] == 2
    assert scores["final_contradictions"] == []

    debate = result.debate_path.read_text(encoding="utf-8")
    assert "Contradiction check" in debate
    assert "shared-record-localstorage" in debate or "shared record" in debate.lower()
    assert "English UI" in debate
