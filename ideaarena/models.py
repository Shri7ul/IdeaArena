"""Pydantic schemas used for all LLM structured outputs and run artifacts."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

Severity = Literal["high", "medium", "low"]


def _coerce_list(value: Any) -> Any:
    """LLMs sometimes return a single string (or null) where a list is expected."""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        return [line.strip("-•* \t") for line in text.splitlines() if line.strip("-•* \t")]
    return value


def _coerce_text(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        parts = []
        for k, v in value.items():
            if isinstance(v, (list, tuple)):
                parts.append(f"{k}: " + "; ".join(_coerce_text(x) for x in v if _coerce_text(x).strip()))
            else:
                parts.append(f"{k}: {_coerce_text(v)}")
        return "\n".join(parts)
    if isinstance(value, (list, tuple)):
        return "; ".join(_coerce_text(v) for v in value if _coerce_text(v).strip())
    return value


class Idea(BaseModel):
    title: str = ""
    one_liner: str = ""
    problem: str = ""
    solution: str = ""
    usp: str = ""
    value_proposition: str = ""
    pitch: str = ""
    target_users: list[str] = Field(default_factory=list)
    architecture: str = ""
    mvp_scope: list[str] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    unverified_claims: list[str] = Field(default_factory=list)

    @field_validator(
        "target_users",
        "mvp_scope",
        "tech_stack",
        "risks",
        "unverified_claims",
        mode="before",
    )
    @classmethod
    def _lists(cls, v: Any) -> Any:
        return _coerce_list(v)

    @field_validator(
        "title",
        "one_liner",
        "problem",
        "solution",
        "usp",
        "value_proposition",
        "pitch",
        "architecture",
        mode="before",
    )
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)


class BuilderBase(BaseModel):
    changes: list[str] = Field(default_factory=list)
    unverified_claims: list[str] = Field(default_factory=list)

    @field_validator("changes", "unverified_claims", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> Any:
        return _coerce_list(v)


class UserValueOutput(BuilderBase):
    problem: str = Field(min_length=3)
    solution: str = Field(min_length=3)
    value_proposition: str = Field(min_length=3)
    target_users: list[str] = Field(default_factory=list)

    @field_validator("target_users", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> Any:
        return _coerce_list(v)

    @field_validator("problem", "solution", "value_proposition", mode="before")
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)


class FeasibilityOutput(BuilderBase):
    architecture: str = Field(min_length=3)
    mvp_scope: list[str] = Field(min_length=1)
    tech_stack: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)

    @field_validator("mvp_scope", "tech_stack", "risks", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> Any:
        return _coerce_list(v)

    @field_validator("architecture", mode="before")
    @classmethod
    def _text(cls, v: Any) -> Any:
        return _coerce_text(v)


class InnovationOutput(BuilderBase):
    title: str = Field(min_length=2)
    one_liner: str = Field(min_length=3)
    usp: str = Field(min_length=3)
    pitch: str = ""

    @field_validator("title", "one_liner", "usp", "pitch", mode="before")
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)


class Objection(BaseModel):
    id: str = ""
    severity: Severity
    reason: str = Field(min_length=3)
    fix: str = Field(min_length=3)
    target: str = ""

    @field_validator("severity", mode="before")
    @classmethod
    def _severity(cls, v: Any) -> Any:
        if isinstance(v, str):
            s = v.strip().lower()
            if s in {"critical", "blocker", "severe", "major"}:
                return "high"
            if s in {"moderate", "med", "medium"}:
                return "medium"
            if s in {"minor", "low"}:
                return "low"
            return s
        return v

    @field_validator("reason", "fix", "target", "id", mode="before")
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)


class CriticOutput(BaseModel):
    verdict: str = ""
    objections: list[Objection] = Field(default_factory=list)

    @field_validator("verdict", mode="before")
    @classmethod
    def _text(cls, v: Any) -> Any:
        return _coerce_text(v)

    @field_validator("objections", mode="before")
    @classmethod
    def _obj_list(cls, v: Any) -> Any:
        if v is None:
            return []
        if isinstance(v, dict):
            return [v]
        return v


class CriterionScore(BaseModel):
    criterion: str = Field(min_length=1)
    score: float = Field(ge=0, le=100)
    weight: float = Field(default=1.0, ge=0)
    reason: str = ""

    @field_validator("criterion", "reason", mode="before")
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)

    @field_validator("score", "weight", mode="before")
    @classmethod
    def _numbers(cls, v: Any) -> Any:
        if isinstance(v, str):
            s = v.strip().rstrip("%")
            try:
                return float(s)
            except ValueError:
                return v
        return v


class OpenIssue(BaseModel):
    id: str
    severity: Severity = "medium"
    reason: str
    fix: str
    source: str = ""
    round: int = 0


class Decision(BaseModel):
    objection_id: str
    decision: Literal["accept", "reject"]
    reason: str = Field(min_length=2)
    resolved: bool = False

    @field_validator("decision", mode="before")
    @classmethod
    def _decision(cls, v: Any) -> Any:
        if isinstance(v, str):
            s = v.strip().lower()
            if s in {"accepted", "accept", "agree", "yes"}:
                return "accept"
            if s in {"rejected", "reject", "disagree", "no"}:
                return "reject"
            return s
        return v

    @field_validator("objection_id", "reason", mode="before")
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)

    @field_validator("resolved", mode="before")
    @classmethod
    def _bool(cls, v: Any) -> Any:
        if isinstance(v, str):
            s = v.strip().lower()
            if s in {"true", "yes", "1"}:
                return True
            if s in {"false", "no", "0"}:
                return False
        return v


class ModeratorOutput(BaseModel):
    decisions: list[Decision] = Field(default_factory=list)
    updated_idea: Idea
    criteria_scores: list[CriterionScore] = Field(min_length=1)
    score_rationale: str = ""

    @field_validator("decisions", mode="before")
    @classmethod
    def _dec_list(cls, v: Any) -> Any:
        return [] if v is None else v

    @field_validator("score_rationale", mode="before")
    @classmethod
    def _text(cls, v: Any) -> Any:
        return _coerce_text(v)


class JudgeQA(BaseModel):
    question: str = Field(min_length=3)
    answer: str = Field(min_length=1)
    evidence_in_idea: bool = True
    evidence_to_collect: list[str] = Field(min_length=1)

    @field_validator("question", "answer", mode="before")
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)

    @field_validator("answer", mode="after")
    @classmethod
    def _defensible_answer(cls, v: str) -> str:
        import re

        norm = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", v.lower())).strip()
        if norm in {
            "no proof",
            "not shown",
            "not shown in the idea",
            "no evidence",
            "not evidenced",
            "cannot answer",
            "none",
            "n a",
            "na",
        }:
            raise ValueError(
                "answer must give a defensible response, not only state that proof is missing"
            )
        return v

    @field_validator("evidence_to_collect", mode="before")
    @classmethod
    def _evidence_list(cls, v: Any) -> Any:
        return _coerce_list(v)

    @field_validator("evidence_to_collect", mode="after")
    @classmethod
    def _evidence_nonempty(cls, v: list[str]) -> list[str]:
        items = [str(item).strip() for item in v if str(item).strip()]
        if not items:
            raise ValueError("evidence_to_collect must list at least one concrete item to collect")
        return items

    @field_validator("evidence_in_idea", mode="before")
    @classmethod
    def _bool(cls, v: Any) -> Any:
        if isinstance(v, str):
            s = v.strip().lower()
            if s in {"true", "yes", "1"}:
                return True
            if s in {"false", "no", "0"}:
                return False
        return v


class FreshJudgeOutput(BaseModel):
    criteria_scores: list[CriterionScore] = Field(default_factory=list)
    verdict: str = "borderline"
    summary: str = ""
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    judge_qa: list[JudgeQA] = Field(default_factory=list)
    remaining_risks: list[str] = Field(default_factory=list)

    @field_validator("criteria_scores", "strengths", "weaknesses", "judge_qa", "remaining_risks", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> Any:
        return _coerce_list(v)

    @field_validator("verdict", "summary", mode="before")
    @classmethod
    def _texts(cls, v: Any) -> Any:
        return _coerce_text(v)


class RunInput(BaseModel):
    idea: str = ""
    theme: str = ""
    rules: str = ""
    criteria: str = ""
    skills: str = ""
    time_budget: str = ""
    lang: str = "english"


class ScoutItem(BaseModel):
    title: str = ""
    url: str = ""
    snippet: str = ""


class ScoutResult(BaseModel):
    used: bool = False
    skipped_reason: str = ""
    query: str = ""
    results: list[ScoutItem] = Field(default_factory=list)


def overall_score(scores: list[CriterionScore]) -> float:
    """Weighted mean of criterion scores (0-100)."""
    if not scores:
        return 0.0
    weights = [max(s.weight, 0.0) for s in scores]
    total_weight = sum(weights)
    if total_weight <= 0:
        return round(sum(s.score for s in scores) / len(scores), 2)
    return round(sum(s.score * w for s, w in zip(scores, weights)) / total_weight, 2)
