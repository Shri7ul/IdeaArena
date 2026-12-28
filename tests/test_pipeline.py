"""Pipeline tests with mocked LLM + HTTP: stop rule, handoff, fresh judge, outputs."""

from __future__ import annotations

import json

import pytest

from conftest import FakeArena, FakeResponse, fake_models_get, make_router_config, ok_json
from ideaarena.config import Config, Limits, ProviderConfig, RoleConfig
from ideaarena.keys import KeyPool
from ideaarena.models import RunInput
from ideaarena.pipeline import PipelineError, run_pipeline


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


# ---------------------------------------------------------------------------
# Stop rule
# ---------------------------------------------------------------------------

def test_stop_rule_stops_when_gain_under_5_percent(tmp_path):
    arena = FakeArena(scores=[80.0, 82.0, 95.0])
    result, _ = _run(tmp_path, arena)

    assert result.rounds_run == 2
    assert "below" in result.stop_reason
    assert arena.counts["moderator"] == 2
    assert arena.counts["fresh_judge"] == 2  # independent judge scores every round
    assert result.calls_used == 18  # (3 builders + 1 rebuttal + 3 critics + 1 moderator + 1 judge) * 2

    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    assert scores["meta"]["rounds_run"] == 2
    assert len(scores["rounds"]) == 2
    assert scores["rounds"][0]["gain"] is None
    assert scores["rounds"][1]["gain"] == pytest.approx(0.025)
    assert scores["rounds"][1]["score"] == 82.0
    assert scores["final_score"]["moderator"] == 82.0
    assert scores["final_score"]["fresh_judge"] == pytest.approx(82.0)
    assert result.final_score == pytest.approx(82.0)


def test_stop_rule_continues_when_gain_is_at_least_5_percent_and_caps_at_3(tmp_path):
    arena = FakeArena(scores=[50.0, 60.0, 72.0])
    result, _ = _run(tmp_path, arena)

    assert result.rounds_run == 3
    assert "Reached max rounds" in result.stop_reason
    assert arena.counts["moderator"] == 3
    assert result.calls_used == 27  # 9 * 3 (3 builders + rebuttal + 3 critics + moderator + judge)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    assert scores["rounds"][0]["gain"] is None
    assert scores["rounds"][1]["gain"] == pytest.approx(0.2)
    assert scores["rounds"][2]["gain"] == pytest.approx(0.2)
    assert scores["rounds"][1]["stop_reason"] == ""
    assert "Reached max rounds" in scores["rounds"][2]["stop_reason"]


def test_stop_rule_exact_5_percent_gain_does_not_stop(tmp_path):
    arena = FakeArena(scores=[80.0, 84.0, 88.0])
    result, _ = _run(tmp_path, arena)
    assert result.rounds_run == 3
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    assert scores["rounds"][1]["gain"] == pytest.approx(0.05)
    assert scores["rounds"][1]["stop_reason"] == ""


def test_max_rounds_one_runs_single_round(tmp_path):
    cfg = make_router_config(max_rounds=1)
    arena = FakeArena(scores=[70.0])
    result, _ = _run(tmp_path, arena, cfg=cfg)
    assert result.rounds_run == 1
    assert "Reached max rounds (1)" in result.stop_reason
    assert result.calls_used == 9  # 8 + fresh judge


# ---------------------------------------------------------------------------
# Score drop: not convergence; restart next round from best version
# ---------------------------------------------------------------------------

def test_score_drop_on_round2_runs_round3_from_best_version(tmp_path):
    arena = FakeArena(scores=[80.0, 70.0, 90.0])
    result, _ = _run(tmp_path, arena)

    assert result.rounds_run == 3
    assert "Reached max rounds (3)" in result.stop_reason
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1, r2, r3 = scores["rounds"]

    assert r2["score"] == 70.0
    assert r2["gain"] == pytest.approx(-0.125)  # drop vs best (round 1), not convergence
    assert r2["score_drop"] is True and r2["restarted_from_best"] is True
    assert r2["stop_reason"] == ""
    assert r2["drop_issue"]["id"] == "r2-score-drop"
    assert "Criteria drops:" in r2["drop_issue"]["reason"]
    assert "Moderator rationale: MOD_RATIONALE_R2" in r2["drop_issue"]["reason"]

    # Round 3 builders restart from round 1's best idea and see the drop issue.
    round3_builder = _joined(_calls(arena, "builder_user_value")[2])
    assert "Problem R1" in round3_builder
    assert "Problem R2" not in round3_builder
    assert "r2-score-drop" in round3_builder
    assert "Round 2 score (70.00) dropped below best round 1 (80.00)" in round3_builder
    round3_critic = _joined(_calls(arena, "critic_judge")[2])
    assert "Problem R3" in round3_critic  # reviews the current round's merged candidate
    assert "Problem R2" not in round3_critic
    assert "r2-score-drop" not in round3_critic  # critics see only the current idea, not open issues
    assert "Review ONLY the CURRENT IDEA" in round3_critic

    # Round 3 improves over the best and becomes the new best version.
    assert r3["score"] == 90.0
    assert r3["gain"] == pytest.approx(0.125)
    assert r3["score_drop"] is False
    assert r3["best_round_after"] == 3
    assert scores["final_idea"]["title"] == "Final Title R3"
    assert scores["final_idea_round"] == 3
    assert scores["final_score"]["moderator"] == 90.0
    assert result.moderator_score == 90.0
    judge_calls = _calls(arena, "fresh_judge")
    assert "Final Title R3" in _joined(judge_calls[2])
    assert "Final Title R1" in _joined(judge_calls[0])


def test_final_idea_and_fresh_judge_use_best_version_not_worse_last_round(tmp_path):
    arena = FakeArena(scores=[80.0, 70.0, 75.0])
    result, _ = _run(tmp_path, arena)

    assert result.rounds_run == 3
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    r1, r2, r3 = scores["rounds"]
    assert r1["score"] == 80.0
    assert r2["score_drop"] is True and r2["restarted_from_best"] is True
    assert r3["score"] == 75.0 and r3["score_drop"] is True
    assert r3["updated_idea"]["title"] == "Final Title R3"  # last idea was worse
    assert "final uses the best version from round 1" in r3["score_drop_note"]

    # Final artifacts and fresh judge use round 1's best idea, not round 3's.
    assert scores["final_idea"]["title"] == "Final Title R1"
    assert scores["final_idea"]["problem"] == "Problem R1"
    assert scores["final_idea_round"] == 1
    assert scores["meta"]["final_idea_round"] == 1
    assert scores["final_score"]["moderator"] == 80.0
    assert result.moderator_score == 80.0

    final = result.final_path.read_text(encoding="utf-8")
    assert final.startswith("# Final Title R1")
    assert "Problem R1" in final
    assert "Final Title R3" not in final and "Problem R3" not in final

    fresh_content = _joined(_calls(arena, "fresh_judge")[0])
    assert "Final Title R1" in fresh_content and "Problem R1" in fresh_content
    assert "Final Title R3" not in fresh_content and "Problem R3" not in fresh_content

    debate = result.debate_path.read_text(encoding="utf-8")
    assert "r2-score-drop" in debate
    assert "Final idea (best version)" in debate


# ---------------------------------------------------------------------------
# Context handoff: only current idea + open issues, no full history
# ---------------------------------------------------------------------------

def test_rounds_pass_only_current_idea_and_open_issues(tmp_path):
    arena = FakeArena(scores=[50.0, 60.0, 72.0])
    _run(tmp_path, arena)

    user_calls = _calls(arena, "builder_user_value")
    assert len(user_calls) == 3

    r2 = _joined(user_calls[1])
    assert "Problem R1" in r2  # current idea from previous round
    assert "OPEN_R1" in r2 and "EXISTING_R1" in r2 and "FIX_OPEN_R1" in r2  # open issues
    assert "REJECTED_R1" not in r2  # rejected objection is dropped
    assert "RESOLVED_R1" not in r2  # resolved objection is dropped
    assert "VERDICT_R1" not in r2  # critic verdict (history) not passed
    assert "USER_CHANGE_R1" not in r2  # previous builder changes not passed
    assert "MOD_ACCEPT_R1" not in r2  # moderator reasoning not passed

    r3 = _joined(user_calls[2])
    assert "Problem R2" in r3
    assert "OPEN_R2" in r3 and "EXISTING_R2" in r3
    assert "OPEN_R1" not in r3 and "USER_CHANGE_R1" not in r3
    assert "USER_CHANGE_R2" not in r3

    # Critics in round 2 see only the current candidate idea and context, never previous open issues/history.
    critic_r2 = _joined(_calls(arena, "critic_judge")[1])
    assert "Problem R2" in critic_r2
    assert "Problem R1" not in critic_r2
    assert "OPEN_R1" not in critic_r2 and "REJECTED_R1" not in critic_r2 and "VERDICT_R1" not in critic_r2
    assert "OPEN ISSUES" not in critic_r2
    assert "Review ONLY the CURRENT IDEA" in critic_r2

    # Moderator in round 2 sees current idea, open issues, current proposals/objections only.
    mod_calls = _calls(arena, "moderator")
    assert len(mod_calls) == 3
    mod_r2 = _joined(mod_calls[1])
    assert "Problem R2" in mod_r2 and "OPEN_R1" in mod_r2 and "USER_CHANGE_R2" in mod_r2
    assert "REJECTED_R1" not in mod_r2 and "VERDICT_R1" not in mod_r2 and "USER_CHANGE_R1" not in mod_r2


def test_moderator_missing_decisions_are_kept_open(tmp_path):
    class OmitDecisionsArena(FakeArena):
        def __call__(self, **kwargs):
            resp = super().__call__(**kwargs)
            system = kwargs["messages"][0]["content"]
            if "impartial moderator" in system:
                data = json.loads(resp["choices"][0]["message"]["content"])
                data["decisions"] = data["decisions"][:1]  # only r1-judge-1
                return ok_json(data)
            return resp

    arena = OmitDecisionsArena(scores=[70.0, 72.0])
    result, _ = _run(tmp_path, arena)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    round1 = scores["rounds"][0]
    assert [o["id"] for o in round1["open_issues"]] == [
        "r1-judge-1",
        "r1-judge-2",
        "r1-loopholes-1",
        "r1-existing-1",
    ]
    assert len(round1["decisions"]) == 4
    fallback = [d for d in round1["decisions"] if "did not rule" in d["reason"]]
    assert len(fallback) == 3 and all(d["decision"] == "accept" and not d["resolved"] for d in fallback)


# ---------------------------------------------------------------------------
# Fresh judge isolation + failure handling
# ---------------------------------------------------------------------------

def test_fresh_judge_sees_only_final_idea_and_criteria(tmp_path):
    arena = FakeArena(scores=[50.0, 60.0, 72.0])
    _run(tmp_path, arena)

    fresh_calls = _calls(arena, "fresh_judge")
    assert len(fresh_calls) == 3  # one independent judge call per round
    assert {c["model"] for c in fresh_calls} == {"openrouter/fresh-judge-m:free"}
    for idx, call in enumerate(fresh_calls, 1):
        content = _joined(call)
        assert "Impact 40%, Feasibility 60%" in content  # criteria
        assert f"Final Title R{idx}" in content and f"Problem R{idx}" in content  # that round's idea
        assert "education" not in content  # theme is not passed
        assert "48h hackathon" not in content  # rules are not passed
        assert "Python, web" not in content  # team skills are not passed
        assert "OPEN_R" not in content and "REJECTED_R" not in content
        assert "VERDICT_R" not in content and "MOD_" not in content
        assert "USER_CHANGE" not in content
        # No other round's idea is visible.
        other = "R2" if idx != 2 else "R1"
        assert f"Final Title {other}" not in content


def test_fresh_judge_failure_degrades_gracefully(tmp_path):
    arena = FakeArena(scores=[70.0, 72.0], fail_fresh_judge=True)
    result, _ = _run(tmp_path, arena)

    assert result.rounds_run == 2
    assert result.final_score == pytest.approx(72.0)  # falls back to moderator score
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    assert scores["fresh_judge"]["verdict"] == "unavailable"
    assert any("Fresh judge failed" in w for w in scores["meta"]["warnings"])
    assert result.final_path.exists()
    assert result.final_path.read_text(encoding="utf-8").startswith("# Final Title R2")


# ---------------------------------------------------------------------------
# Inputs: empty idea, scout, banglish
# ---------------------------------------------------------------------------

def test_empty_idea_uses_ideator(tmp_path):
    inp = RunInput(idea="", theme="climate", criteria="Impact", lang="english")
    arena = FakeArena(scores=[70.0, 72.0])
    result, _ = _run(tmp_path, arena, inp=inp)

    assert arena.counts["ideator"] == 1
    assert result.scores["models_used"]["ideator"] == {"provider": "groq", "model": "ideator-m"}
    first_builder = _calls(arena, "builder_user_value")[0]
    assert "Ideator Title" in _joined(first_builder)


def test_scout_skipped_with_warning_when_no_tavily_key(tmp_path):
    arena = FakeArena(scores=[70.0, 72.0])
    result, notes = _run(tmp_path, arena, tavily_keys=[])
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))

    assert scores["scout"]["used"] is False
    assert "TAVILY_KEYS" in scores["scout"]["skipped_reason"]
    assert any("Scout skipped" in w for w in scores["meta"]["warnings"])
    assert any("Scout skipped" in n for n in notes)
    # Builders are told scout was skipped instead of being told there are no competitors.
    first_builder = _joined(_calls(arena, "builder_user_value")[0])
    assert "Scout skipped" in first_builder


def test_scout_results_are_passed_to_prompts(tmp_path):
    posts = []

    def fake_post(url, json=None, timeout=None):
        posts.append(json)
        return FakeResponse(
            200,
            {"results": [{"title": "ExistingApp", "url": "https://example.com/app", "content": "Already does study planning"}]},
        )

    arena = FakeArena(scores=[70.0, 72.0])
    result, _ = _run(tmp_path, arena, tavily_keys=["tvly-testkey12345"], http_post=fake_post)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))

    assert scores["scout"]["used"] is True
    assert scores["scout"]["results"][0]["title"] == "ExistingApp"
    assert len(posts) == 1 and posts[0]["api_key"] == "tvly-testkey12345"
    assert "student hackathon idea" in posts[0]["query"]
    assert "ExistingApp" in _joined(_calls(arena, "builder_user_value")[0])
    assert "ExistingApp" in _joined(_calls(arena, "critic_existing")[0])


def test_scout_failure_warns_and_redacts_key(tmp_path):
    def failing_post(url, json=None, timeout=None):
        raise RuntimeError("connection exploded for tvly-testkey12345")

    arena = FakeArena(scores=[70.0, 72.0])
    result, _ = _run(tmp_path, arena, tavily_keys=["tvly-testkey12345"], http_post=failing_post)
    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    assert scores["scout"]["used"] is False
    assert any("Scout skipped" in w for w in scores["meta"]["warnings"])
    blob = json.dumps(scores) + result.final_path.read_text(encoding="utf-8") + result.debate_path.read_text(encoding="utf-8")
    assert "tvly-testkey12345" not in blob


def test_banglish_language_instruction_and_headings(tmp_path):
    inp = RunInput(idea="Study planner idea", criteria="Impact", lang="banglish")
    arena = FakeArena(scores=[70.0, 72.0])
    result, _ = _run(tmp_path, arena, inp=inp)

    final = result.final_path.read_text(encoding="utf-8")
    assert "Problem (Somossa)" in final
    assert "Solution (Samadhan)" in final
    assert "USP (Alada bhab)" in final
    assert "Architecture (Kivabe kaj kore)" in final
    assert "MVP Scope (Ki ki banabo)" in final
    assert "Judge Q&A (Bicharoker proshno o uttor)" in final
    assert "Remaining risks (Baki risk)" in final

    debate = result.debate_path.read_text(encoding="utf-8")
    assert "IdeaArena Torko" in debate

    system = arena.calls[0]["messages"][0]["content"]
    assert "Banglish" in system and "Latin script" in system


# ---------------------------------------------------------------------------
# Outputs + secrets
# ---------------------------------------------------------------------------

def test_final_md_scores_json_and_no_secret_leaks(tmp_path):
    keys = {
        "groq": ["SUPERSECRETKEY123", "SECONDGROQKEY456"],
        "openrouter": ["ORKEYSECRET789", "SECONDORKEY000"],
    }
    arena = FakeArena(scores=[80.0, 82.0])
    result, _ = _run(tmp_path, arena, keys=keys)

    final = result.final_path.read_text(encoding="utf-8")
    for heading in [
        "## Problem",
        "## Solution",
        "## USP",
        "## Architecture",
        "## MVP Scope",
        "## Judge Q&A",
        "## Remaining risks",
        "## Unverified claims / assumptions",
    ]:
        assert heading in final
    assert final.startswith("# Final Title R2")
    assert "82.0/100" in final
    assert "FRESH_RISK" in final and "RISK_R2" in final
    assert "Why will users use it?" in final
    assert "Not evidenced in the idea" in final
    assert "Evidence to collect" in final
    assert "pilot usage logs from a small set of users" in final
    assert "CLAIM_R2" in final

    debate = result.debate_path.read_text(encoding="utf-8")
    assert "Round 1" in debate and "Round 2" in debate
    assert "critic_judge" in debate and "builder_user_value" in debate
    assert "OPEN_R1" in debate and "REJECTED_R1" in debate
    assert "Fresh judge" in debate

    scores = json.loads(result.scores_path.read_text(encoding="utf-8"))
    for key in ["meta", "models", "models_used", "scout", "rounds", "final_score", "fresh_judge", "final_idea"]:
        assert key in scores
    assert scores["final_idea"]["title"] == "Final Title R2"
    assert scores["models"]["builder_user_value"] == {"provider": "groq", "model": "builder-user-m"}
    assert scores["meta"]["calls_used"] == 18
    assert scores["final_score"]["fresh_judge"] == pytest.approx(82.0)
    assert scores["meta"]["stop_reason"]

    # Different models across builders, critics, moderator, fresh judge.
    role_models = {r: f"{m['provider']}/{m['model']}" for r, m in scores["models"].items()}
    teams = [
        ["builder_user_value", "builder_feasibility", "builder_innovation"],
        ["critic_judge", "critic_loopholes", "critic_existing"],
        ["moderator"],
        ["fresh_judge"],
    ]
    seen = set()
    for team in teams:
        for role in team:
            assert role_models[role] not in seen
            seen.add(role_models[role])

    # No key values in any artifact.
    blob = final + debate + result.scores_path.read_text(encoding="utf-8")
    for values in keys.values():
        for value in values:
            assert value not in blob

    # Token cap: per-role requests never exceed limits.max_tokens_per_call (500 in tests).
    assert arena.calls and all(c["max_tokens"] <= 500 for c in arena.calls)


def test_no_models_available_raises_pipeline_error(tmp_path):
    cfg = make_router_config()

    def dead_get(url, headers=None, params=None, timeout=None):
        return FakeResponse(500, {})

    arena = FakeArena()
    with pytest.raises(PipelineError):
        _run(tmp_path, arena, cfg=cfg, http_get=dead_get)


def test_missing_roles_raises_pipeline_error(tmp_path):
    cfg = make_router_config()
    cfg.roles = {k: v for k, v in cfg.roles.items() if k != "moderator"}
    arena = FakeArena()
    with pytest.raises(PipelineError) as excinfo:
        _run(tmp_path, arena, cfg=cfg)
    assert "moderator" in str(excinfo.value)
