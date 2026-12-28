"""Shared test helpers: fake clocks, fake LLM responses, fake HTTP."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from ideaarena.config import Config, Limits, ProviderConfig, RoleConfig

GROQ_MODELS = ["whisper-large-v3", "builder-user-m", "critic-judge-m", "ideator-m"]
OPENROUTER_PAID_MODELS = [
    "openai/gpt-4.1-mini",
    "openai/gpt-4.1-mini:batch",
    "x-ai/grok-4.3",
]
OPENROUTER_FREE_MODELS = [
    "builder-feas-m:free",
    "builder-innov-m:free",
    "critic-loop-m:free",
    "critic-exist-m:free",
    "moderator-m:free",
    "fresh-judge-m:free",
]
OPENROUTER_MODELS = (
    OPENROUTER_PAID_MODELS
    + ["meta-llama/llama-guard-4-12b:free"]
    + OPENROUTER_FREE_MODELS
)

ROLE_BY_MODEL = {
    "ideator-m": "ideator",
    "builder-user-m": "builder_user_value",
    "builder-feas-m:free": "builder_feasibility",
    "builder-innov-m:free": "builder_innovation",
    "critic-judge-m": "critic_judge",
    "critic-loop-m:free": "critic_loopholes",
    "critic-exist-m:free": "critic_existing",
    "moderator-m:free": "moderator",
    "fresh-judge-m:free": "fresh_judge",
}


class FakeClock:
    def __init__(self, start: float = 1000.0):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeResponse:
    def __init__(self, status_code: int = 200, json_data: Any = None, headers: dict | None = None, text: str = ""):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}
        self.text = text

    def json(self) -> Any:
        if isinstance(self._json, Exception):
            raise self._json
        return self._json


def ok_response(content: str) -> dict:
    return {"choices": [{"message": {"content": content}}]}


def ok_json(payload: Any) -> dict:
    return ok_response(json.dumps(payload))


class FakeCompletion:
    """Callable standing in for litellm.completion; handler(kwargs, call_no)."""

    def __init__(self, handler):
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        result = self.handler(kwargs, len(self.calls))
        if isinstance(result, Exception):
            raise result
        return result


def make_router_config(
    *,
    max_tokens: int = 500,
    max_calls: int = 60,
    max_json_retries: int = 1,
    timeout: float = 10.0,
    default_retry_after: float = 30.0,
    max_retry_after: float = 300.0,
    max_rounds: int = 3,
    stop_gain_threshold: float = 0.05,
) -> Config:
    limits = Limits(
        max_tokens_per_call=max_tokens,
        max_calls_per_run=max_calls,
        request_timeout_seconds=timeout,
        max_json_retries=max_json_retries,
        max_rounds=max_rounds,
        stop_gain_threshold=stop_gain_threshold,
        default_retry_after_seconds=default_retry_after,
        max_retry_after_seconds=max_retry_after,
        max_scout_results=3,
    )
    providers = {
        "groq": ProviderConfig("groq", "GROQ_KEYS", "https://groq.test/openai/v1", "https://groq.test/openai/v1/models", timeout),
        "openrouter": ProviderConfig(
            "openrouter", "OPENROUTER_KEYS", "https://openrouter.test/api/v1", "https://openrouter.test/api/v1/models", timeout
        ),
    }
    roles = {
        "ideator": RoleConfig("ideator", "groq", ["ideator-m"]),
        "builder_user_value": RoleConfig("builder_user_value", "groq", ["builder-user-m"]),
        "builder_feasibility": RoleConfig("builder_feasibility", "openrouter", ["builder-feas-m:free"]),
        "builder_innovation": RoleConfig("builder_innovation", "openrouter", ["builder-innov-m:free"]),
        "critic_judge": RoleConfig("critic_judge", "groq", ["critic-judge-m"]),
        "critic_loopholes": RoleConfig("critic_loopholes", "openrouter", ["critic-loop-m:free"]),
        "critic_existing": RoleConfig("critic_existing", "openrouter", ["critic-exist-m:free"]),
        "moderator": RoleConfig("moderator", "openrouter", ["moderator-m:free"]),
        "fresh_judge": RoleConfig("fresh_judge", "openrouter", ["fresh-judge-m:free"]),
    }
    return Config(limits=limits, providers=providers, roles=roles)


def _openrouter_entry(model_id: str) -> dict:
    is_free = model_id.endswith(":free")
    return {
        "id": model_id,
        "pricing": {
            "prompt": "0" if is_free else "0.0000004",
            "completion": "0" if is_free else "0.0000016",
        },
    }


def fake_models_get(url: str, headers: dict | None = None, params: dict | None = None, timeout: float = 0):
    if "openrouter.test" in url:
        return FakeResponse(200, {"data": [_openrouter_entry(m) for m in OPENROUTER_MODELS]})
    if "groq.test" in url:
        return FakeResponse(200, {"data": [{"id": m} for m in GROQ_MODELS]})
    return FakeResponse(404, {})


class FakeArena:
    """Deterministic fake LLM for pipeline tests, keyed by model -> role."""

    _TOPICS = {
        1: {
            "open": ("OPEN_R1 problem framing lacks a concrete garage workflow", "FIX_OPEN_R1"),
            "rejected": ("REJECTED_R1 pitch wording nitpick about tone", "FIX_REJECTED_R1"),
            "resolved": ("RESOLVED_R1 demo risk is handled by a fallback script", "FIX_RESOLVED_R1"),
            "existing": ("EXISTING_R1 offline conflict handling overlaps with known ledgers", "FIX_EXISTING_R1"),
        },
        2: {
            "open": ("OPEN_R2 feasibility concern about low-end browser storage limits", "FIX_OPEN_R2"),
            "rejected": ("REJECTED_R2 title capitalization nitpick", "FIX_REJECTED_R2"),
            "resolved": ("RESOLVED_R2 offline sync edge case is covered by retry logic", "FIX_RESOLVED_R2"),
            "existing": ("EXISTING_R2 adoption evidence for drivers is missing from the pilot plan", "FIX_EXISTING_R2"),
        },
        3: {
            "open": ("OPEN_R3 impact measurement plan is vague for the final demo", "FIX_OPEN_R3"),
            "rejected": ("REJECTED_R3 slide color choice nitpick", "FIX_REJECTED_R3"),
            "resolved": ("RESOLVED_R3 privacy note is addressed by local-only data", "FIX_RESOLVED_R3"),
            "existing": ("EXISTING_R3 pricing evidence for garages is not established", "FIX_EXISTING_R3"),
        },
    }

    def __init__(
        self,
        scores: list[float] | None = None,
        fail_fresh_judge: bool = False,
        criteria: list[str] | None = None,
        judge_scores: list[float] | None = None,
    ):
        self.scores = list(scores or [60.0, 64.0, 70.0])
        self.judge_scores = list(judge_scores) if judge_scores is not None else list(self.scores)
        self.fail_fresh_judge = fail_fresh_judge
        self.criteria = criteria or ["Impact", "Feasibility"]
        self.calls: list[dict[str, Any]] = []
        self.counts: dict[str, int] = defaultdict(int)

    def _topic(self, n: int) -> dict[str, tuple[str, str]]:
        return self._TOPICS.get(n, self._TOPICS[3])

    def __call__(self, **kwargs: Any) -> Any:
        model = kwargs["model"]
        provider, name = model.split("/", 1)
        mapped_role = ROLE_BY_MODEL.get(name)
        if mapped_role is None:
            raise AssertionError(f"unexpected model {model}")
        prompt_text = "\n".join(str(m.get("content", "")) for m in kwargs["messages"])
        # Fresh judge behavior follows the prompt, so fallback models also act as fresh judges.
        is_fresh_prompt = "fresh judge for a hackathon preliminary round" in prompt_text
        is_rebuttal_prompt = "answering critic objections BEFORE" in prompt_text
        if is_fresh_prompt:
            role = "fresh_judge"
        elif is_rebuttal_prompt:
            role = "builder_rebuttal"
        else:
            role = mapped_role
        self.calls.append(
            {
                "role": role,
                "model_role": mapped_role,
                "provider": provider,
                "model": model,
                "messages": kwargs["messages"],
                "max_tokens": kwargs.get("max_tokens"),
                "api_key": kwargs.get("api_key"),
            }
        )
        self.counts[role] += 1
        n = self.counts[role]

        if role == "ideator":
            return ok_json(
                {
                    "title": "Ideator Title",
                    "one_liner": "Ideator one liner",
                    "problem": "Ideator problem",
                    "solution": "Ideator solution",
                    "usp": "Ideator USP",
                    "value_proposition": "Ideator value",
                    "pitch": "Ideator pitch",
                    "target_users": ["students"],
                    "architecture": "Ideator arch",
                    "mvp_scope": ["demo"],
                    "tech_stack": ["Python"],
                    "risks": ["ideator risk"],
                    "unverified_claims": ["ideator claim"],
                }
            )
        if role == "builder_rebuttal":
            return ok_json(
                {
                    "rebuttals": [
                        {
                            "objection_id": f"r{n}-judge-1",
                            "response": (
                                "Feasible with a pretrained model or off-the-shelf library; "
                                "keep the core feature."
                            ),
                            "feasible_approach": (
                                "Use a pretrained model or hosted API instead of training from scratch."
                            ),
                            "keep_core_feature": True,
                        }
                    ],
                    "core_features_to_keep": ["core feature from user idea"],
                }
            )
        if role == "builder_user_value":
            return ok_json(
                {
                    "problem": f"Problem R{n}",
                    "solution": f"Solution R{n}",
                    "value_proposition": f"Value R{n}",
                    "target_users": ["students"],
                    "changes": [f"USER_CHANGE_R{n}"],
                    "unverified_claims": [f"USER_CLAIM_R{n}"],
                }
            )
        if role == "builder_feasibility":
            return ok_json(
                {
                    "architecture": f"Architecture R{n}",
                    "mvp_scope": [f"MVP R{n}"],
                    "tech_stack": ["Python", "LiteLLM"],
                    "risks": [f"RISK_R{n}"],
                    "changes": [f"FEAS_CHANGE_R{n}"],
                    "unverified_claims": [],
                }
            )
        if role == "builder_innovation":
            return ok_json(
                {
                    "title": f"Title R{n}",
                    "one_liner": f"OneLiner R{n}",
                    "usp": f"USP R{n}",
                    "pitch": f"Pitch R{n}",
                    "changes": [f"INNOV_CHANGE_R{n}"],
                    "unverified_claims": [],
                }
            )
        topics = self._topic(n)
        if role == "critic_judge":
            return ok_json(
                {
                    "verdict": f"VERDICT_R{n} harsh",
                    "objections": [
                        {"severity": "high", "reason": topics["open"][0], "fix": topics["open"][1], "target": "problem"},
                        {"severity": "low", "reason": topics["rejected"][0], "fix": topics["rejected"][1], "target": "pitch"},
                    ],
                }
            )
        if role == "critic_loopholes":
            return ok_json(
                {
                    "verdict": f"LOOP_VERDICT_R{n}",
                    "objections": [
                        {"severity": "high", "reason": topics["resolved"][0], "fix": topics["resolved"][1], "target": "architecture"}
                    ],
                }
            )
        if role == "critic_existing":
            return ok_json(
                {
                    "verdict": f"EXIST_VERDICT_R{n}",
                    "objections": [
                        {"severity": "medium", "reason": topics["existing"][0], "fix": topics["existing"][1], "target": "usp"}
                    ],
                }
            )
        if role == "moderator":
            score = self.scores[min(n - 1, len(self.scores) - 1)]
            return ok_json(
                {
                    "decisions": [
                        {"objection_id": f"r{n}-judge-1", "decision": "accept", "reason": f"MOD_ACCEPT_R{n}", "resolved": False},
                        {"objection_id": f"r{n}-judge-2", "decision": "reject", "reason": f"MOD_REJECT_R{n}", "resolved": False},
                        {"objection_id": f"r{n}-loopholes-1", "decision": "accept", "reason": f"MOD_RESOLVED_R{n}", "resolved": True},
                        {"objection_id": f"r{n}-existing-1", "decision": "accept", "reason": f"MOD_EXIST_R{n}", "resolved": False},
                    ],
                    "updated_idea": {
                        "title": f"Final Title R{n}",
                        "one_liner": f"OneLiner R{n}",
                        "problem": f"Problem R{n}",
                        "solution": f"Solution R{n}",
                        "usp": f"USP R{n}",
                        "value_proposition": f"Value R{n}",
                        "pitch": f"Pitch R{n}",
                        "target_users": ["students"],
                        "architecture": f"Architecture R{n}",
                        "mvp_scope": [f"MVP R{n}"],
                        "tech_stack": ["Python", "LiteLLM"],
                        "risks": [f"RISK_R{n}"],
                        "unverified_claims": [f"CLAIM_R{n}"],
                    },
                    "criteria_scores": [
                        {"criterion": self.criteria[0], "score": score, "weight": 2, "reason": "r"},
                        {"criterion": self.criteria[1], "score": score, "weight": 1, "reason": "r"},
                    ],
                    "score_rationale": f"MOD_RATIONALE_R{n}",
                }
            )
        if role == "fresh_judge":
            if self.fail_fresh_judge:
                raise RuntimeError("fresh judge down")
            judge_score = self.judge_scores[min(n - 1, len(self.judge_scores) - 1)]
            return ok_json(
                {
                    "criteria_scores": [
                        {"criterion": self.criteria[0], "score": judge_score, "weight": 2, "reason": "fresh reason"},
                        {"criterion": self.criteria[1], "score": judge_score, "weight": 1, "reason": "fresh reason"},
                    ],
                    "verdict": "accept",
                    "summary": "FRESH_SUMMARY",
                    "strengths": ["clear demo"],
                    "weaknesses": ["thin evidence"],
                    "judge_qa": [
                        {
                            "question": "Why will users use it?",
                            "answer": "The idea targets a concrete user workflow and the demo can show the core task end to end.",
                            "evidence_in_idea": True,
                            "evidence_to_collect": ["usability test notes from target users"],
                        },
                        {
                            "question": "What is your traction?",
                            "answer": "The idea is still at prototype stage; present a small pilot plan as a hypothesis to validate.",
                            "evidence_in_idea": False,
                            "evidence_to_collect": [
                                "pilot usage logs from a small set of users",
                                "interview notes from target users",
                            ],
                        },
                    ],
                    "remaining_risks": ["FRESH_RISK"],
                }
            )
        raise AssertionError(f"unhandled role {role}")
