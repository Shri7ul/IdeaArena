"""Deterministic grounding checks for generated ideas.

This module enforces rules that should not depend on the model obeying a prompt:
- numbers in generated text must come from user input or cited Scout sources;
- critic objections that quote absent text, mention unsupported numbers, or duplicate
  another objection are rejected before the moderator sees them;
- merged ideas are checked for contradictions with rules and target users.
"""

from __future__ import annotations

import difflib
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from .models import FreshJudgeOutput, Idea, Objection, RunInput, ScoutResult

NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_.])\d+(?:[.,]\d+)*")
_PAREN_RE = re.compile(r"\([^()]*\)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_CLAUSE_SPLIT_RE = re.compile(r"(?<!\d)[,;](?!\d)\s*|\s*;\s*")

_UNIT_WORDS = (
    r"%|percent(?:age)?|minutes?|mins?|hours?|hrs?|days?|din|weeks?|soptah|months?|years?|bochor|"
    r"seconds?|secs?|mb|gb|kb|tb|taka|tk|bdt|usd|members?|people|persons?|participants?|respondents?|"
    r"users?|drivers?|garages?|interviews?|thousand|million|billion|lakh|lac|crore|numbers?|times?|bar|"
    r"jon|gulo|khana|ta|ti"
)
_UNIT_AFTER_RE = re.compile(r"^(?:\s*-\s*|\s+)?(" + _UNIT_WORDS + r")(?![A-Za-z])", re.IGNORECASE)
_RANGE_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:-|–|—|->|to)\s*\d+(?:[.,]\d+)*\s*(?:-\s*|\s+)?(" + _UNIT_WORDS + r")(?![A-Za-z])",
    re.IGNORECASE,
)

TEXT_FIELDS = (
    "title",
    "one_liner",
    "problem",
    "solution",
    "usp",
    "value_proposition",
    "pitch",
    "architecture",
)
LIST_FIELDS = (
    "target_users",
    "mvp_scope",
    "tech_stack",
    "risks",
    "unverified_claims",
)

_QUOTE_PATTERNS = [
    re.compile(r'"([^"\n]{2,})"'),
    re.compile(r"(?<!\w)'([^'\n]{2,}?)'(?!\w)"),
    re.compile(r"“([^”\n]{2,})”"),
    re.compile(r"‘([^’\n]{2,})’"),
    re.compile(r"`([^`\n]{2,})`"),
]


def _normalize_number(token: str) -> str:
    raw = token.replace(",", "")
    try:
        dec = Decimal(raw).normalize()
        text = format(dec, "f")
    except InvalidOperation:
        return raw
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _normalize_unit(raw: str) -> str:
    unit = raw.lower().strip()
    if unit in {"%", "percent", "percentage"} or unit.startswith("percent"):
        return "%"
    if unit.startswith("min"):
        return "minute"
    if unit.startswith("hour") or unit.startswith("hr"):
        return "hour"
    if unit in {"day", "days", "din"}:
        return "day"
    if unit.startswith("week") or unit == "soptah":
        return "week"
    if unit.startswith("month"):
        return "month"
    if unit.startswith("year") or unit == "bochor":
        return "year"
    if unit.startswith("sec"):
        return "second"
    if unit in {"mb", "gb", "kb", "tb"}:
        return unit
    if unit in {"taka", "tk", "bdt"}:
        return "taka"
    if unit == "usd":
        return "usd"
    if unit.startswith("member"):
        return "member"
    if unit in {
        "people",
        "person",
        "persons",
        "participant",
        "participants",
        "respondent",
        "respondents",
        "number",
        "numbers",
        "jon",
        "gulo",
        "khana",
        "ta",
        "ti",
    }:
        return "count"
    if unit.startswith("user"):
        return "user"
    if unit.startswith("driver"):
        return "driver"
    if unit.startswith("garage"):
        return "garage"
    if unit.startswith("interview"):
        return "interview"
    if unit.startswith("time") or unit == "bar":
        return "times"
    if unit in {"lakh", "lac"}:
        return "lakh"
    return unit


def extract_numeric_claims(text: str) -> list[tuple[str, str]]:
    """Extract (normalized number, unit) claims in first-seen order.

    Identifiers such as R1, Q2, v1, or ESP32 are ignored. Units/percentages are
    attached so that a criteria weight like 30 does not authorize '30 minutes'.
    """
    value = str(text or "")
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for match in NUMBER_RE.finditer(value):
        number = _normalize_number(match.group(0))
        after = value[match.end() : match.end() + 40]
        range_match = _RANGE_UNIT_AFTER_RE.match(after)
        if range_match:
            unit = _normalize_unit(range_match.group(1))
        else:
            unit_match = _UNIT_AFTER_RE.match(after)
            unit = _normalize_unit(unit_match.group(1)) if unit_match else "plain"
        claim = (number, unit)
        if claim not in seen:
            seen.add(claim)
            out.append(claim)
    return out


def extract_numbers(text: str) -> list[str]:
    """Return normalized numeric tokens in first-seen order."""
    out: list[str] = []
    seen: set[str] = set()
    for number, _unit in extract_numeric_claims(text):
        if number not in seen:
            seen.add(number)
            out.append(number)
    return out


def _claim_display(claim: tuple[str, str]) -> str:
    number, unit = claim
    if unit == "plain":
        return number
    if unit == "%":
        return f"{number}%"
    return f"{number} {unit}"


def allowed_claims(inp: RunInput, scout: ScoutResult | None = None) -> set[tuple[str, str]]:
    """Numeric claims allowed in generated text: user input plus cited Scout results."""
    parts = [inp.idea, inp.theme, inp.rules, inp.criteria, inp.skills, inp.time_budget]
    if scout is not None and scout.used:
        parts.append(scout.query)
        for item in scout.results:
            parts.extend([item.title, item.url, item.snippet])
    allowed: set[tuple[str, str]] = set()
    for part in parts:
        allowed.update(extract_numeric_claims(part))
    return allowed


def criteria_weight_percent_claims(inp: RunInput) -> set[tuple[str, str]]:
    """Percent forms of criteria weights (e.g. 'Problem relevance 30%')."""
    return {(number, "%") for number, _unit in extract_numeric_claims(inp.criteria)}


def objection_allowed_claims(
    inp: RunInput, scout: ScoutResult | None = None
) -> set[tuple[str, str]]:
    """Claims allowed in critic objections: grounded claims plus criteria weights as %."""
    return allowed_claims(inp, scout) | criteria_weight_percent_claims(inp)


def unsupported_numbers(text: str, allowed: set[tuple[str, str]]) -> list[str]:
    """Return display strings for numeric claims not supported by allowed claims."""
    allowed_numbers_only = {number for number, _unit in allowed}
    out: list[str] = []
    seen: set[tuple[str, str]] = set()
    for claim in extract_numeric_claims(text):
        number, unit = claim
        if claim in seen:
            continue
        seen.add(claim)
        if claim in allowed:
            continue
        if unit == "plain" and number in allowed_numbers_only:
            continue
        out.append(_claim_display(claim))
    return out


def normalize_text(text: str) -> str:
    value = str(text or "").lower()
    value = value.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    value = re.sub(r"[^\w%]+", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def idea_text(idea: Idea) -> str:
    parts: list[str] = []
    for field in TEXT_FIELDS + LIST_FIELDS:
        value = getattr(idea, field)
        if isinstance(value, list):
            parts.extend(str(item) for item in value)
        else:
            parts.append(str(value))
    return "\n".join(parts)


def dedupe_removed_claims(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for claim in claims:
        key = normalize_text(str(claim.get("text", "")))
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(claim)
    return out


def _remove_unsupported_parentheticals(
    text: str, allowed: set[tuple[str, str]], field: str, removed: list[dict[str, Any]]
) -> str:
    def replace(match: re.Match[str]) -> str:
        chunk = match.group(0)
        bad = unsupported_numbers(chunk, allowed)
        if bad:
            removed.append(
                {"field": field, "text": chunk.strip("() "), "numbers": bad}
            )
            return " "
        return chunk

    return _PAREN_RE.sub(replace, text)


def sanitize_text(
    text: str, allowed: set[tuple[str, str]], field: str = "text"
) -> tuple[str, list[dict[str, Any]]]:
    """Remove clauses/parentheticals containing unsupported numbers.

    Returns the cleaned text and a list of removed claim records. Sentences without
    unsupported numbers are preserved; only offending clauses are dropped.
    """
    raw = str(text or "")
    removed: list[dict[str, Any]] = []
    if not raw.strip():
        return "", removed

    cleaned = _remove_unsupported_parentheticals(raw, allowed, field, removed)
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(cleaned) if s.strip()]
    kept_sentences: list[str] = []
    for sentence in sentences:
        end = sentence[-1] if sentence[-1] in ".!?" else ""
        body = sentence.rstrip(".!?")
        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(body) if c.strip()]
        kept_clauses: list[str] = []
        for clause in clauses:
            bad = unsupported_numbers(clause, allowed)
            if bad:
                removed.append({"field": field, "text": clause, "numbers": bad})
            else:
                kept_clauses.append(clause)
        if kept_clauses:
            joined = ", ".join(kept_clauses)
            if end:
                joined += end
            kept_sentences.append(joined)

    result = " ".join(kept_sentences).strip()
    result = re.sub(r"\s+([,.!?;:])", r"\1", result)
    result = re.sub(r"\s{2,}", " ", result).strip()
    return result, removed


def sanitize_idea(
    idea: Idea, allowed: set[tuple[str, str]]
) -> tuple[Idea, list[dict[str, Any]]]:
    """Return a copy of the idea with unsupported numeric claims removed."""
    data = idea.model_dump()
    removed: list[dict[str, Any]] = []
    for field in TEXT_FIELDS:
        value, found = sanitize_text(str(data.get(field, "")), allowed, field)
        data[field] = value
        removed.extend(found)
    for field in LIST_FIELDS:
        items: list[str] = []
        for item in data.get(field) or []:
            value, found = sanitize_text(str(item), allowed, field)
            removed.extend(found)
            if value.strip():
                items.append(value.strip())
        data[field] = items
    return Idea.model_validate(data), dedupe_removed_claims(removed)


def sanitize_json_text(
    value: Any, allowed: set[tuple[str, str]], field: str = "text"
) -> tuple[Any, list[dict[str, Any]]]:
    """Recursively sanitize string values in a JSON-like structure."""
    if isinstance(value, str):
        return sanitize_text(value, allowed, field)
    if isinstance(value, list):
        out: list[Any] = []
        removed: list[dict[str, Any]] = []
        for idx, item in enumerate(value):
            cleaned, found = sanitize_json_text(item, allowed, f"{field}[{idx}]")
            removed.extend(found)
            if isinstance(cleaned, str) and not cleaned.strip():
                continue
            out.append(cleaned)
        return out, removed
    if isinstance(value, dict):
        out_dict: dict[str, Any] = {}
        removed = []
        for key, item in value.items():
            cleaned, found = sanitize_json_text(item, allowed, f"{field}.{key}")
            removed.extend(found)
            out_dict[key] = cleaned
        return out_dict, removed
    return value, []


def sanitize_judge_output(
    fresh: FreshJudgeOutput, allowed: set[tuple[str, str]]
) -> tuple[FreshJudgeOutput, list[dict[str, Any]]]:
    """Strip unsupported numeric claims from judge narrative/Q&A without changing scores."""
    data = fresh.model_dump()
    removed: list[dict[str, Any]] = []
    summary, found = sanitize_text(data.get("summary", ""), allowed, "judge.summary")
    data["summary"] = summary
    removed.extend(found)

    for list_field in ("strengths", "weaknesses", "remaining_risks"):
        items: list[str] = []
        for idx, item in enumerate(data.get(list_field) or []):
            cleaned, found = sanitize_text(str(item), allowed, f"judge.{list_field}[{idx}]")
            removed.extend(found)
            if cleaned.strip():
                items.append(cleaned.strip())
        data[list_field] = items

    clean_qa: list[dict[str, Any]] = []
    for idx, qa in enumerate(data.get("judge_qa") or []):
        question, found = sanitize_text(
            str(qa.get("question", "")), allowed, f"judge.judge_qa[{idx}].question"
        )
        removed.extend(found)
        if len(question.strip()) < 3:
            question = "Judge follow-up question"
        answer, found = sanitize_text(
            str(qa.get("answer", "")), allowed, f"judge.judge_qa[{idx}].answer"
        )
        removed.extend(found)
        if not answer.strip():
            answer = (
                "The idea does not provide direct evidence for this point; validate it with the "
                "evidence plan below."
            )
        evidence: list[str] = []
        for eidx, item in enumerate(qa.get("evidence_to_collect") or []):
            cleaned, found = sanitize_text(
                str(item), allowed, f"judge.judge_qa[{idx}].evidence_to_collect[{eidx}]"
            )
            removed.extend(found)
            if cleaned.strip():
                evidence.append(cleaned.strip())
        if not evidence:
            evidence = [
                "Collect direct artifacts, test results, or user feedback for this question."
            ]
        clean_qa.append(
            {
                "question": question,
                "answer": answer,
                "evidence_in_idea": qa.get("evidence_in_idea", False),
                "evidence_to_collect": evidence,
            }
        )
    data["judge_qa"] = clean_qa
    return FreshJudgeOutput.model_validate(data), dedupe_removed_claims(removed)


def extract_quoted_spans(text: str) -> list[str]:
    """Extract quoted claim-like spans (multi-word or containing a digit)."""
    spans: list[str] = []
    seen: set[str] = set()
    for pattern in _QUOTE_PATTERNS:
        for match in pattern.finditer(str(text or "")):
            span = match.group(1).strip()
            if len(span) < 2:
                continue
            if len(span.split()) < 2 and not any(ch.isdigit() for ch in span):
                continue
            key = normalize_text(span)
            if key and key not in seen:
                seen.add(key)
                spans.append(span)
    return spans


_PARAPHRASE_MIN_COVERAGE = 0.8
_PARAPHRASE_WINDOW_SLACK = 4


def _span_numbers_grounded(span: str, haystack_claims: set[tuple[str, str]]) -> bool:
    haystack_numbers = {number for number, _unit in haystack_claims}
    for number, unit in extract_numeric_claims(span):
        if (number, unit) in haystack_claims:
            continue
        if unit == "plain" and number in haystack_numbers:
            continue
        return False
    return True


def _stem_token(token: str) -> str:
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def _is_paraphrase_quote(span: str, haystack: str, haystack_claims: set[tuple[str, str]]) -> bool:
    """Accept a quoted span whose tokens appear close together in the haystack.

    Numeric claims in the span must still be grounded in the haystack, so stale
    quoted claims (e.g. 'dispute reduction 70%') remain rejected.
    """
    if not _span_numbers_grounded(span, haystack_claims):
        return False
    span_tokens = {_stem_token(token) for token in normalize_text(span).split()}
    if len(span_tokens) < 2:
        return False
    hay_tokens = [_stem_token(token) for token in haystack.split()]
    window_size = len(span_tokens) + _PARAPHRASE_WINDOW_SLACK
    if len(hay_tokens) < len(span_tokens):
        return False
    for start in range(0, len(hay_tokens) - len(span_tokens) + 1):
        window = set(hay_tokens[start : start + window_size])
        coverage = len(span_tokens & window) / len(span_tokens)
        if coverage >= _PARAPHRASE_MIN_COVERAGE:
            return True
    return False


def absent_quote(text: str, idea: Idea, extra_text: str = "") -> str:
    """Return the first quoted span not present in the current idea or provided context.

    Exact (normalized) matches are preferred; close paraphrases whose tokens appear
    together in the idea/context are also accepted. extra_text should contain Scout
    findings and rules/criteria context (not the original user idea), so stale claims
    removed from the current idea are rejected.
    """
    haystack = normalize_text(idea_text(idea) + "\n" + str(extra_text or ""))
    haystack_claims = set(extract_numeric_claims(haystack))
    for span in extract_quoted_spans(text):
        normalized = normalize_text(span)
        if normalized in haystack:
            continue
        if _is_paraphrase_quote(span, haystack, haystack_claims):
            continue
        return span
    return ""


def objection_rejection_reason(
    objection: Objection,
    idea: Idea,
    allowed: set[tuple[str, str]],
    extra_text: str = "",
) -> str:
    """Return why an objection must be rejected, or '' when it is acceptable.

    Quotes are checked across reason/fix/target; unsupported numbers are checked only
    in reason and target so fix suggestions may mention concrete numbers.
    """
    quoted_text = " ".join([objection.reason, objection.fix, objection.target])
    quote = absent_quote(quoted_text, idea, extra_text)
    if quote:
        return f"quotes text absent from current idea: '{quote}'"
    bad_numbers = unsupported_numbers(
        " ".join([objection.reason, objection.target]), allowed
    )
    if bad_numbers:
        return (
            "mentions unsupported number(s) not in user input or cited sources: "
            + ", ".join(bad_numbers)
        )
    return ""


def is_near_duplicate(a: str, b: str) -> bool:
    na, nb = normalize_text(a), normalize_text(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    union = ta | tb
    jaccard = len(ta & tb) / len(union) if union else 0.0
    return ratio >= 0.84 or (ratio >= 0.62 and jaccard >= 0.48)


def _matches(patterns: list[str], text: str) -> bool:
    return any(re.search(pattern, text, flags=re.IGNORECASE) for pattern in patterns)


_HARDWARE_TERM_RE = re.compile(
    r"\b(esp32|rfid|nfc|arduino|raspberry\s*pi|external\s+hardware|hardware\s+kit)\b",
    re.IGNORECASE,
)
_HARDWARE_NEGATION_RE = re.compile(
    r"\b(no|not|never|cannot|can't|isn't|aren't|won't|doesn't|don't|without|avoid\w*|remove\w*|"
    r"exclude\w*|drop\w*|skip\w*|optional|future|out\s+of\s+scope)\b.{0,60}"
    r"\b(esp32|rfid|nfc|arduino|raspberry\s*pi|external\s+hardware|hardware\s+kit)\b"
    r"|\b(esp32|rfid|nfc|arduino|raspberry\s*pi|external\s+hardware|hardware\s+kit)\b.{0,60}"
    r"\b(no|not|never|cannot|can't|isn't|aren't|won't|doesn't|don't|removed|dropped|excluded|"
    r"skipped|optional|future|out\s+of\s+scope)\b",
    re.IGNORECASE,
)


def _positive_hardware_text(text: str) -> str:
    """Return sentences that actually depend on hardware, ignoring negated mentions."""
    positive: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", str(text or "")):
        sentence = sentence.strip()
        if not sentence or not _HARDWARE_TERM_RE.search(sentence):
            continue
        if _HARDWARE_NEGATION_RE.search(sentence):
            continue
        positive.append(sentence)
    return " ".join(positive)


def detect_contradictions(idea: Idea, inp: RunInput) -> list[dict[str, Any]]:
    """Check the merged idea for explicit contradictions with rules and target users."""
    full = idea_text(idea).lower()
    target_text = " ".join(idea.target_users).lower()
    context = " ".join(
        [inp.idea, inp.theme, inp.rules, inp.criteria, inp.skills, inp.time_budget]
    ).lower()
    mvp_text = " ".join(
        list(idea.mvp_scope)
        + [idea.solution, idea.usp, idea.value_proposition, idea.one_liner]
    ).lower()
    arch_text = " ".join(
        [idea.architecture, idea.solution, " ".join(idea.tech_stack), " ".join(idea.mvp_scope)]
    ).lower()
    out: list[dict[str, Any]] = []

    shared_claim = _matches(
        [
            r"\bshared\s+(record|ledger|view|account|history|data)\b",
            r"\bsame\s+(record|ledger|view|account|history)\b",
            r"\bboth\s+(sides|users|parties)\b",
            r"\b(garage\s+owner|owner)\b.{0,100}\b(driver|drivers)\b.{0,100}\b(shared|same|sync)\b",
            r"\b(driver|drivers)\b.{0,100}\b(garage\s+owner|owner)\b.{0,100}\b(shared|same|sync)\b",
        ],
        full,
    )
    local_storage = _matches(
        [r"\b(localstorage|local\s+storage|indexeddb|browser\s+storage|client-side\s+storage)\b"],
        full,
    )
    has_auth = _matches(
        [
            r"\b(login|log\s*in|auth|authentication|authorization|account|pin|otp|session|token|user\s+id|driver\s+id|access\s+control|role-based)\b"
        ],
        full,
    )
    server_text = re.sub(
        r"\b(no|without|not\s+require|does\s+not\s+require|no\s+need\s+for)\s+(backend|server|api|sync|database|cloud)\b",
        "",
        arch_text,
    )
    has_server_sync = _matches(
        [
            r"\b(server|backend|api|cloud|sync|firebase|supabase|sqlite|database|flask|fastapi|django|postgres|mysql|mongodb|websocket|realtime)\b"
        ],
        server_text,
    )
    if shared_claim and local_storage and not has_auth:
        if not has_server_sync:
            reason = (
                "Idea claims a shared record between garage owner and driver but stores it only in "
                "localStorage/IndexedDB, which is per-browser and cannot be shared across devices."
            )
        else:
            reason = (
                "Idea claims a shared record between garage owner and driver but relies on "
                "localStorage/IndexedDB without specifying a shared login/account or conflict-resolution "
                "mechanism; localStorage alone is not a shared source of truth."
            )
        out.append(
            {
                "key": "shared-record-localstorage",
                "severity": "high",
                "target": "architecture / mvp_scope",
                "reason": reason,
                "fix": (
                    "Make the server-side database the source of truth keyed by garage/driver with a "
                    "login or PIN and explicit offline sync/conflict rules; use localStorage only as a cache."
                ),
            }
        )

    english_ui = _matches(
        [
            r"\benglish\s+(ui|interface|language|labels?|text)\b",
            r"\b(ui|interface)\s+(in\s+)?english\b",
        ],
        mvp_text + " " + full,
    )
    bangla_ui = _matches(
        [
            r"\b(bangla|bengali|banglish)\s+(ui|interface|language|labels?|text)\b",
            r"\b(ui|interface)\s+(in\s+)?(bangla|bengali|banglish)\b",
        ],
        mvp_text + " " + full,
    )
    low_literacy_context = _matches(
        [
            r"\b(low[- ]literacy|illiterate|non[- ]literate|informal\s+(economy|workers?|sector)|rickshaw|garage|driver|drivers|bangladesh|bangla|bengali)\b"
        ],
        context + " " + target_text,
    )
    if english_ui and not bangla_ui and low_literacy_context:
        out.append(
            {
                "key": "english-ui-low-literacy",
                "severity": "high",
                "target": "mvp_scope / target_users",
                "reason": (
                    "MVP specifies an English UI while the target users/context imply low-literacy or "
                    "Bangla-first informal workers; this contradicts usability for the intended users."
                ),
                "fix": (
                    "Use a Bangla/Banglish, icon-first UI with minimal text, or justify English with "
                    "validated user evidence and add local-language labels."
                ),
            }
        )

    low_end_rule = _matches(
        [r"\b(low[- ]end|basic|feature)\s+phones?\b"], context + " " + full
    )
    hardware_text = " ".join(
        list(idea.mvp_scope)
        + list(idea.tech_stack)
        + [idea.architecture, idea.solution]
    )
    hardware = bool(_positive_hardware_text(hardware_text))
    if low_end_rule and hardware:
        out.append(
            {
                "key": "hardware-vs-low-end-phones",
                "severity": "high",
                "target": "mvp_scope / tech_stack",
                "reason": (
                    "Rules require the solution to work on low-end phones, but the merged MVP/tech stack "
                    "depends on extra hardware (ESP32/RFID/NFC)."
                ),
                "fix": (
                    "Remove extra hardware from the MVP and demo the phone-only flow; keep hardware as a "
                    "future extension if needed."
                ),
            }
        )

    return out
