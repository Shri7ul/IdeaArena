"""Live model discovery, role->model resolution, and resilient LLM calls."""

from __future__ import annotations

import fnmatch
import json
import re
import time
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable

import httpx
import litellm
from pydantic import BaseModel, ValidationError

from .config import Config, ProviderConfig, Redactor
from .keys import KeyPool, KeyState

# Keep LiteLLM quiet and let us own retries/fallbacks.
litellm.drop_params = True
litellm.suppress_debug_info = True
try:  # pragma: no cover - attribute varies across versions
    litellm.set_verbose = False
except Exception:  # pragma: no cover
    pass


class RouterError(RuntimeError):
    """Base error for routing/LLM failures."""


class BudgetExceeded(RouterError):
    """Raised when the per-run call cap would be exceeded."""


class AllCandidatesFailed(RouterError):
    """Raised when every key/model/provider candidate failed for a role."""


class PaidModelError(RouterError):
    """Raised when an OpenRouter role resolves to a non-free (paid) model."""


class CandidateFailed(Exception):
    """Internal: one model candidate is exhausted."""


class EmptyResponse(Exception):
    """Internal: provider returned no text."""


class JsonParseError(Exception):
    """Raised when no JSON value can be extracted from a reply."""


@dataclass(frozen=True)
class ModelChoice:
    provider: str
    model: str

    @property
    def litellm_model(self) -> str:
        return f"{self.provider}/{self.model}"

    @property
    def label(self) -> str:
        return f"{self.provider}/{self.model}"


@dataclass
class CallResult:
    text: str
    provider: str
    model: str
    role: str
    key_index: int
    attempts: int

    @property
    def choice(self) -> ModelChoice:
        return ModelChoice(self.provider, self.model)


# ---------------------------------------------------------------------------
# Error classification + retry-after parsing
# ---------------------------------------------------------------------------

def _status_code(exc: Any) -> int | None:
    status = getattr(exc, "status_code", None)
    if status is None:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None) if resp is not None else None
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def classify_error(exc: Exception) -> str:
    if isinstance(exc, EmptyResponse):
        return "empty"
    status = _status_code(exc)
    name = type(exc).__name__.lower()
    text = str(exc).lower()
    if status == 429 and ("free-models-per-day" in text or "free model daily" in text):
        return "daily_quota"
    if status == 429 and ("rate-limited upstream" in text or "temporarily rate-limited" in text):
        return "model_rate_limit"
    if status == 429 or "ratelimit" in name or "rate_limit" in name or "rate limit" in text or "too many requests" in text:
        return "rate_limit"
    if status == 402 or "requires more credits" in text or "can only afford" in text or "insufficient credits" in text:
        return "credits"
    if status in (401, 403) or "authentication" in name or "permission" in name or "unauthorized" in text or "invalid api key" in text:
        return "auth"
    if status == 404 or "notfound" in name or "not found" in text or "no longer available" in text or "does not exist" in text:
        return "model_unavailable"
    if status == 400 or "badrequest" in name or "invalid model" in text:
        return "bad_request"
    if isinstance(exc, TimeoutError) or "timeout" in name or "timed out" in text or "timeout" in text:
        return "timeout"
    if status in (500, 502, 503, 504) or any(
        tok in name or tok in text for tok in ("serviceunavailable", "internalserver", "apiconnection", "connection")
    ):
        return "transient"
    return "unknown"


def _merge_headers(obj: Any, out: dict[str, str]) -> None:
    if obj is None:
        return
    headers = getattr(obj, "headers", None)
    if headers is None and isinstance(obj, dict):
        headers = obj
    if headers is None:
        return
    try:
        items = headers.items()
    except Exception:
        return
    for k, v in items:
        out.setdefault(str(k).lower(), str(v))


def parse_retry_after(
    exc: Any,
    default: float = 30.0,
    max_seconds: float = 300.0,
) -> float:
    """Read retry-after seconds from headers or error text; clamped to [0.5, max]."""
    headers: dict[str, str] = {}
    _merge_headers(getattr(exc, "response", None), headers)
    _merge_headers(exc, headers)

    seconds: float | None = None
    for name in ("retry-after-ms", "retry-after", "x-ratelimit-reset-after"):
        if name not in headers:
            continue
        val = headers[name].strip()
        try:
            s = float(val)
            if name == "retry-after-ms":
                s /= 1000.0
            if s >= 0:
                seconds = s
                break
        except ValueError:
            if name == "retry-after":
                try:
                    dt = parsedate_to_datetime(val)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    delta = dt.timestamp() - time.time()
                    if delta > 0:
                        seconds = delta
                        break
                except Exception:
                    pass

    if seconds is None:
        msg = str(exc)
        patterns = [
            r"retry[-_ ]?after[^0-9]{0,24}(\d+(?:\.\d+)?)",
            r"retry in[^0-9]{0,12}(\d+(?:\.\d+)?)\s*(?:s|sec|seconds)",
            r"try again in[^0-9]{0,12}(\d+(?:\.\d+)?)\s*(?:s|sec|seconds)",
            r"try again in[^0-9]{0,12}(\d+(?:\.\d+)?)",
            r"wait[^0-9]{0,12}(\d+(?:\.\d+)?)\s*(?:s|sec|seconds)",
        ]
        for pat in patterns:
            m = re.search(pat, msg, re.I)
            if m:
                try:
                    seconds = float(m.group(1))
                    break
                except ValueError:
                    pass

    if seconds is None:
        seconds = default
    return max(0.5, min(float(seconds), float(max_seconds)))


# ---------------------------------------------------------------------------
# JSON extraction + repair prompt
# ---------------------------------------------------------------------------

def extract_json(text: str) -> Any:
    """Extract the first valid JSON value from model output (fences/prose tolerant)."""
    if not text or not text.strip():
        raise JsonParseError("empty response")
    s = text.strip().lstrip("\ufeff")

    candidates: list[str] = []
    for m in re.finditer(r"```(?:json|JSON)?\s*(.*?)```", s, re.S):
        block = m.group(1).strip()
        if block:
            candidates.append(block)
    candidates.append(s)

    decoder = json.JSONDecoder()
    for cand in candidates:
        try:
            return json.loads(cand)
        except Exception:
            pass
        first_obj = cand.find("{")
        first_arr = cand.find("[")
        if first_obj != -1 and (first_arr == -1 or first_obj < first_arr):
            # The reply starts an object first: only try there. Never descend into
            # inner arrays of a truncated object (that would accept a partial reply).
            positions = [first_obj]
        elif first_arr != -1:
            positions = [first_arr] + ([first_obj] if first_obj != -1 else [])
        else:
            positions = []
        for pos in positions:
            try:
                obj, _ = decoder.raw_decode(cand, pos)
                return obj
            except Exception:
                continue
    raise JsonParseError("no valid JSON value found in response")


def build_repair_messages(base_messages: list[dict[str, str]], previous_text: str, error_text: str) -> list[dict[str, str]]:
    return list(base_messages) + [
        {"role": "assistant", "content": previous_text[:4000]},
        {
            "role": "user",
            "content": (
                "Your previous reply was not valid for the required JSON schema.\n"
                f"Error: {error_text}\n"
                "Return ONLY the corrected JSON object, no markdown fences, no commentary."
            ),
        },
    ]


def extract_content(resp: Any) -> str:
    """Get assistant text from a LiteLLM response object or dict."""
    if isinstance(resp, dict):
        choices = resp.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            return "".join(
                (p.get("text", "") if isinstance(p, dict) else str(getattr(p, "text", ""))) for p in content
            )
        return content or ""
    choices = getattr(resp, "choices", None) or []
    if not choices:
        return ""
    msg = getattr(choices[0], "message", None)
    content = getattr(msg, "content", None)
    if isinstance(content, list):
        parts: list[str] = []
        for p in content:
            if isinstance(p, dict):
                parts.append(str(p.get("text", "")))
            else:
                parts.append(str(getattr(p, "text", "")))
        return "".join(parts)
    return content or ""


# ---------------------------------------------------------------------------
# Model discovery
# ---------------------------------------------------------------------------

_EXCLUDE_TOKENS = (
    "embed",
    "whisper",
    "tts",
    "audio",
    "transcribe",
    "moderation",
    "guard",
    "rerank",
    "nano-banana",
    "lyria",
    "orpheus",
    "robotics",
    "computer-use",
    "safeguard",
    "image",
    "antigravity",
)


def is_chat_model(provider: str, model: str) -> bool:
    m = model.lower()
    if any(tok in m for tok in _EXCLUDE_TOKENS):
        return False
    if provider == "gemini" and "omni" in m:
        return False
    if provider == "openrouter" and (":batch" in m or ":tee" in m):
        return False
    return True


def _parse_model_ids(provider: str, data: Any) -> list[str]:
    if not isinstance(data, dict):
        return []
    if provider == "gemini":
        out: list[str] = []
        for m in data.get("models", []) or []:
            if not isinstance(m, dict):
                continue
            name = str(m.get("name", "")).replace("models/", "")
            methods = m.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            if name:
                out.append(name)
        return out
    return [str(m["id"]) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]


def _zero_price(value: Any) -> bool:
    try:
        return float(value) == 0.0
    except (TypeError, ValueError):
        return False


def is_openrouter_free_model(entry: dict[str, Any]) -> bool:
    """Only ':free' OpenRouter models with zero prompt and completion price are allowed."""
    model_id = str(entry.get("id", ""))
    if not model_id.endswith(":free"):
        return False
    pricing = entry.get("pricing")
    if not isinstance(pricing, dict):
        return False
    return _zero_price(pricing.get("prompt")) and _zero_price(pricing.get("completion"))


def _parse_openrouter_catalog(data: Any) -> tuple[list[str], set[str]]:
    """Split OpenRouter models into allowed zero-priced ':free' ids and paid/blocked ids."""
    free: list[str] = []
    paid: set[str] = set()
    if not isinstance(data, dict):
        return free, paid
    for m in data.get("data") or []:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        model_id = str(m["id"])
        if is_openrouter_free_model(m):
            free.append(model_id)
        else:
            paid.add(model_id)
    return free, paid


@dataclass
class ModelCatalog:
    models: dict[str, list[str]]
    paid_models: dict[str, set[str]]
    warnings: list[str]


def fetch_provider_models(
    pcfg: ProviderConfig,
    pool: KeyPool,
    redactor: Redactor | None = None,
    http_get: Callable[..., Any] | None = None,
    timeout: float = 20.0,
) -> tuple[list[str], set[str], list[str]]:
    """Fetch a provider's live model list. Returns (allowed_ids, paid_ids, warnings)."""
    redactor = redactor or Redactor()
    http_get = http_get or httpx.get
    warnings: list[str] = []

    if pcfg.name == "openrouter":
        try:
            r = http_get(
                pcfg.models_url,
                headers={"User-Agent": "IdeaArena/0.1", "Accept": "application/json"},
                timeout=timeout,
            )
        except Exception as exc:
            return [], set(), [f"openrouter: model list request failed ({redactor(f'{type(exc).__name__}: {exc}')[:160]})"]
        if getattr(r, "status_code", 0) != 200:
            return [], set(), [f"openrouter: model list HTTP {getattr(r, 'status_code', '?')}"]
        try:
            free_ids, paid_ids = _parse_openrouter_catalog(r.json())
        except Exception:
            return [], set(), ["openrouter: model list was not valid JSON"]
        if not free_ids:
            warnings.append("openrouter: no zero-priced ':free' models available; paid models are blocked")
        return free_ids, paid_ids, warnings

    tried: set[int] = set()
    last_err = ""
    while True:
        key = pool.next_available(pcfg.name, exclude=tried)
        if key is None:
            break
        tried.add(key.index)
        if pcfg.name == "gemini":
            headers = {"User-Agent": "IdeaArena/0.1", "Accept": "application/json"}
            params: dict[str, str] | None = {"key": key.value}
        else:
            headers = {
                "User-Agent": "IdeaArena/0.1",
                "Accept": "application/json",
                "Authorization": f"Bearer {key.value}",
            }
            params = None
        try:
            r = http_get(pcfg.models_url, headers=headers, params=params, timeout=timeout)
        except Exception as exc:
            last_err = redactor(f"{type(exc).__name__}: {exc}")[:160]
            continue
        status = getattr(r, "status_code", 0)
        if status == 429:
            seconds = parse_retry_after(_HeaderHolder(getattr(r, "headers", {})), default=30.0, max_seconds=300.0)
            pool.mark_cooldown(key, seconds)
            warnings.append(f"{pcfg.name}: model list rate limited (key #{key.index} cooled {seconds:.1f}s)")
            continue
        if status in (401, 403):
            pool.mark_cooldown(key, 300.0)
            warnings.append(f"{pcfg.name}: model list auth error (key #{key.index} cooled)")
            continue
        if status != 200:
            last_err = f"HTTP {status}"
            continue
        try:
            data = r.json()
        except Exception:
            last_err = "invalid JSON"
            continue
        ids = _parse_model_ids(pcfg.name, data)
        if ids:
            return ids, set(), warnings
        last_err = "empty model list"
    if last_err:
        warnings.append(f"{pcfg.name}: model list unavailable ({last_err})")
    return [], set(), warnings


class _HeaderHolder:
    """Tiny adapter so parse_retry_after can read httpx response headers."""

    def __init__(self, headers: Any):
        self.headers = headers


def fetch_all_models(
    config: Config,
    pool: KeyPool,
    redactor: Redactor | None = None,
    http_get: Callable[..., Any] | None = None,
) -> ModelCatalog:
    models: dict[str, list[str]] = {}
    paid_models: dict[str, set[str]] = {}
    warnings: list[str] = []
    for name, pcfg in config.providers.items():
        if not pool.has_keys(name):
            warnings.append(f"{name}: no API keys configured; provider skipped")
            continue
        ids, paid, warns = fetch_provider_models(pcfg, pool, redactor=redactor, http_get=http_get)
        models[name] = ids
        paid_models[name] = paid
        warnings.extend(warns)
        if not ids:
            warnings.append(f"{name}: live model list unavailable/empty; provider skipped")
    return ModelCatalog(models=models, paid_models=paid_models, warnings=warnings)


# ---------------------------------------------------------------------------
# Role -> model resolution
# ---------------------------------------------------------------------------

def match_model(pattern: str, model: str) -> bool:
    if pattern == model:
        return True
    if any(ch in pattern for ch in "*?["):
        if fnmatch.fnmatch(model, pattern):
            return True
    return model.startswith(pattern) or pattern in model


def _ranked_chat_models(provider: str, ids: list[str]) -> list[str]:
    chat = [
        m
        for m in ids
        if is_chat_model(provider, m) and (provider != "openrouter" or m.endswith(":free"))
    ]

    def sort_key(m: str) -> tuple:
        free = ":free" in m
        if provider == "gemini":
            low = m.lower()
            tier = 0 if "lite" in low else (1 if "flash" in low else 2)
            return (free, tier, ids.index(m))
        return (free, 0, ids.index(m))

    # Prefer non-free models (less rate limiting) on providers where both exist.
    # OpenRouter is already filtered to ':free' only.
    return sorted(chat, key=sort_key)


def _validate_openrouter_paid_picks(config: Config, paid_models: dict[str, set[str]] | None) -> None:
    """Fail loudly if config preferences match a paid OpenRouter model."""
    paid = (paid_models or {}).get("openrouter") or set()
    if not paid:
        return
    for role_name, role in config.roles.items():
        if role.provider != "openrouter":
            continue
        for pattern in role.prefer:
            if pattern in paid:
                raise PaidModelError(
                    f"Config error: role '{role_name}' picks paid OpenRouter model '{pattern}'. "
                    "OpenRouter is restricted to zero-priced ':free' models."
                )
            matches = sorted(m for m in paid if match_model(pattern, m))
            if matches:
                raise PaidModelError(
                    f"Config error: role '{role_name}' prefer pattern '{pattern}' matches paid OpenRouter "
                    f"model(s): {', '.join(matches[:3])}. OpenRouter is restricted to zero-priced ':free' models."
                )


def resolve_role_models(
    config: Config,
    pool: KeyPool,
    models_by_provider: dict[str, list[str]],
    paid_models: dict[str, set[str]] | None = None,
) -> tuple[dict[str, ModelChoice], list[str]]:
    """Resolve every configured role to a live, available model; avoid duplicates."""
    _validate_openrouter_paid_picks(config, paid_models)
    available = [p for p in config.providers if pool.has_keys(p) and models_by_provider.get(p)]
    resolved: dict[str, ModelChoice] = {}
    warnings: list[str] = []
    used: set[tuple[str, str]] = set()

    for role_name, role in config.roles.items():
        order = [role.provider] + [p for p in available if p != role.provider]
        chosen: ModelChoice | None = None
        for provider in order:
            if provider not in available:
                continue
            ids = _ranked_chat_models(provider, models_by_provider.get(provider, []))
            for pattern in role.prefer:
                # Exact matches win over prefix/substring matches for the same pattern.
                if pattern in ids and (provider, pattern) not in used:
                    chosen = ModelChoice(provider, pattern)
                    break
                for m in ids:
                    if match_model(pattern, m) and (provider, m) not in used:
                        chosen = ModelChoice(provider, m)
                        break
                if chosen:
                    break
            if chosen:
                break
            for m in ids:
                if (provider, m) not in used:
                    chosen = ModelChoice(provider, m)
                    break
            if chosen:
                break
        if chosen is None:
            # Last resort: allow a duplicate rather than leaving the role unresolved.
            for provider in order:
                ids = _ranked_chat_models(provider, models_by_provider.get(provider, []))
                if ids:
                    chosen = ModelChoice(provider, ids[0])
                    break
        if chosen is None:
            warnings.append(f"role '{role_name}': no model available")
            continue
        if (chosen.provider, chosen.model) in used:
            warnings.append(f"role '{role_name}': forced to reuse {chosen.label}")
        used.add((chosen.provider, chosen.model))
        resolved[role_name] = chosen
    return resolved, warnings


def build_candidates(
    role_name: str,
    config: Config,
    pool: KeyPool,
    models_by_provider: dict[str, list[str]],
    resolved: dict[str, ModelChoice],
) -> list[ModelChoice]:
    """Ordered fallback candidates for a role: primary -> other roles -> generic."""
    primary = resolved.get(role_name)
    candidates: list[ModelChoice] = []
    seen: set[tuple[str, str]] = set()

    def add(provider: str, model: str) -> None:
        if not provider or not model or not pool.has_keys(provider):
            return
        key = (provider, model)
        if key in seen:
            return
        seen.add(key)
        candidates.append(ModelChoice(provider, model))

    if primary:
        add(primary.provider, primary.model)

    others = [m for r, m in resolved.items() if r != role_name]
    primary_provider = primary.provider if primary else ""
    others_sorted = sorted(others, key=lambda m: 0 if m.provider == primary_provider else 1)
    for m in others_sorted:
        add(m.provider, m.model)

    for provider in config.providers:
        if not pool.has_keys(provider):
            continue
        for m in _ranked_chat_models(provider, models_by_provider.get(provider, []))[:4]:
            add(provider, m)
    return candidates


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

class Router:
    def __init__(
        self,
        config: Config,
        pool: KeyPool,
        models_by_provider: dict[str, list[str]],
        resolved: dict[str, ModelChoice],
        completion_fn: Callable[..., Any] | None = None,
        redactor: Redactor | None = None,
        clock: Callable[[], float] | None = None,
    ):
        self.config = config
        self.limits = config.limits
        self.pool = pool
        self.models_by_provider = models_by_provider
        for role_name, choice in resolved.items():
            if choice.provider == "openrouter" and not choice.model.endswith(":free"):
                raise PaidModelError(
                    f"Config error: role '{role_name}' resolved to paid OpenRouter model '{choice.model}'. "
                    "OpenRouter is restricted to zero-priced ':free' models."
                )
        self.resolved = resolved
        self._completion_fn = completion_fn
        self.redactor = redactor or Redactor(pool.all_values())
        self.clock = clock or pool.clock
        self.calls_used = 0
        self.max_calls = int(self.limits.max_calls_per_run)
        self.call_log: list[dict[str, Any]] = []
        self.actual_models: dict[str, ModelChoice] = {}
        self.disabled_candidates: set[ModelChoice] = set()

    def candidates_for(self, role: str) -> list[ModelChoice]:
        return [
            c
            for c in build_candidates(role, self.config, self.pool, self.models_by_provider, self.resolved)
            if c not in self.disabled_candidates
        ]

    def _reserve_call(self) -> None:
        if self.calls_used >= self.max_calls:
            raise BudgetExceeded(f"Call budget exhausted ({self.max_calls} calls per run).")
        self.calls_used += 1

    def _completion(self, **kwargs: Any) -> Any:
        fn = self._completion_fn or litellm.completion
        return fn(**kwargs)

    def _build_kwargs(
        self,
        cand: ModelChoice,
        key: KeyState,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
    ) -> dict[str, Any]:
        pcfg = self.config.providers[cand.provider]
        timeout = float(pcfg.timeout_seconds or self.limits.request_timeout_seconds)
        kwargs: dict[str, Any] = {
            "model": cand.litellm_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "timeout": timeout,
            "api_key": key.value,
            "num_retries": 0,
        }
        if cand.provider in ("openrouter", "groq") and pcfg.base_url:
            kwargs["api_base"] = pcfg.base_url
        if cand.provider == "openrouter":
            # Free reasoning models otherwise burn the whole token budget on hidden reasoning
            # and return empty/truncated content. Models that require reasoning reject this
            # with 400 and are skipped by the fallback chain.
            kwargs["extra_body"] = {"reasoning": {"enabled": False}}
        return kwargs

    def _attempt_candidate(
        self,
        role: str,
        cand: ModelChoice,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
    ) -> CallResult:
        tried_keys: set[int] = set()
        transient_failures = 0
        terminal_failures = 0
        non_terminal_failures = 0
        errors: list[str] = []
        while True:
            key = self.pool.next_available(cand.provider, exclude=tried_keys)
            if key is None:
                if not tried_keys:
                    errors.append(f"{cand.provider}: all keys cooling down")
                break
            tried_keys.add(key.index)
            self._reserve_call()
            try:
                resp = self._completion(**self._build_kwargs(cand, key, messages, max_tokens, temperature))
                text = extract_content(resp)
                if not text or not text.strip():
                    raise EmptyResponse("empty response")
                self.pool.mark_used(key)
                self.actual_models[role] = cand
                self.call_log.append(
                    {"role": role, "provider": cand.provider, "model": cand.model, "ok": True}
                )
                return CallResult(
                    text=text,
                    provider=cand.provider,
                    model=cand.model,
                    role=role,
                    key_index=key.index,
                    attempts=len(tried_keys),
                )
            except BudgetExceeded:
                raise
            except Exception as exc:
                kind = classify_error(exc)
                safe = self.redactor(f"{type(exc).__name__}: {exc}")[:280]
                self.call_log.append(
                    {
                        "role": role,
                        "provider": cand.provider,
                        "model": cand.model,
                        "ok": False,
                        "error_kind": kind,
                    }
                )
                if kind == "daily_quota":
                    # Free-model daily request limit is account-wide and resets slowly.
                    cooldown = float(self.limits.max_retry_after_seconds)
                    self.pool.mark_cooldown(key, cooldown)
                    non_terminal_failures += 1
                    errors.append(
                        f"{cand.provider}/{cand.model}: free daily quota exhausted "
                        f"(key #{key.index} cooled {cooldown:.0f}s)"
                    )
                    continue
                if kind == "model_rate_limit":
                    # Upstream model limit (common on OpenRouter ':free'); the key itself is fine.
                    self.disabled_candidates.add(cand)
                    errors.append(f"{cand.provider}/{cand.model}: model rate-limited upstream ({safe})")
                    break
                if kind == "rate_limit":
                    seconds = parse_retry_after(
                        exc,
                        default=float(self.limits.default_retry_after_seconds),
                        max_seconds=float(self.limits.max_retry_after_seconds),
                    )
                    self.pool.mark_cooldown(key, seconds)
                    non_terminal_failures += 1
                    errors.append(f"{cand.provider}/{cand.model}: 429 (key #{key.index} cooled {seconds:.1f}s)")
                    continue  # next key for the same model
                if kind == "auth":
                    self.pool.mark_cooldown(key, float(self.limits.max_retry_after_seconds))
                    non_terminal_failures += 1
                    errors.append(f"{cand.provider}/{cand.model}: auth error (key #{key.index} cooled)")
                    continue
                if kind in ("model_unavailable", "credits"):
                    # May be key/account-specific (e.g. Gemini model access differs per key),
                    # so try the next key before giving up on this model.
                    terminal_failures += 1
                    label = "model unavailable" if kind == "model_unavailable" else "insufficient credits"
                    errors.append(f"{cand.provider}/{cand.model}: {label} ({safe})")
                    continue
                if kind == "bad_request":
                    terminal_failures += 1
                    errors.append(f"{cand.provider}/{cand.model}: bad request ({safe})")
                    break
                if kind == "empty":
                    non_terminal_failures += 1
                    errors.append(f"{cand.provider}/{cand.model}: empty response")
                    break
                # timeout / transient / unknown: limited retries, then next candidate
                transient_failures += 1
                non_terminal_failures += 1
                errors.append(f"{cand.provider}/{cand.model}: {kind} ({safe})")
                if transient_failures >= 2:
                    break
                tried_keys.discard(key.index)
                continue
        if terminal_failures > 0 and non_terminal_failures == 0:
            # Every key failed for a model-level reason: skip this model for the rest of the run.
            self.disabled_candidates.add(cand)
        raise CandidateFailed("; ".join(errors[-4:]))

    def call_text(
        self,
        role: str,
        messages: list[dict[str, str]],
        max_tokens: int | None = None,
        temperature: float = 0.2,
    ) -> CallResult:
        cap = int(self.limits.max_tokens_per_call)
        tokens = min(int(max_tokens or cap), cap)
        candidates = self.candidates_for(role)
        if not candidates:
            raise AllCandidatesFailed(f"Role '{role}' has no candidate models.")
        errors: list[str] = []
        for cand in candidates:
            try:
                return self._attempt_candidate(role, cand, messages, tokens, temperature)
            except CandidateFailed as exc:
                errors.append(f"[{cand.label}] {exc}")
        raise AllCandidatesFailed(f"Role '{role}' failed on all candidates: " + " | ".join(errors[-4:]))

    def call_json(
        self,
        role: str,
        messages: list[dict[str, str]],
        schema: type[BaseModel],
        max_tokens: int | None = None,
        temperature: float = 0.2,
    ) -> tuple[Any, CallResult]:
        cap = int(self.limits.max_tokens_per_call)
        tokens = min(int(max_tokens or cap), cap)
        candidates = self.candidates_for(role)
        if not candidates:
            raise AllCandidatesFailed(f"Role '{role}' has no candidate models.")
        errors: list[str] = []
        for cand in candidates:
            current_messages = list(messages)
            for attempt in range(int(self.limits.max_json_retries) + 1):
                try:
                    res = self._attempt_candidate(role, cand, current_messages, tokens, temperature)
                except CandidateFailed as exc:
                    errors.append(f"[{cand.label}] {exc}")
                    break
                try:
                    data = extract_json(res.text)
                    parsed = schema.model_validate(data)
                    return parsed, res
                except (JsonParseError, ValidationError) as exc:
                    err_text = self.redactor(f"{type(exc).__name__}: {exc}")[:500]
                    errors.append(f"[{cand.label}] invalid JSON/schema: {err_text}")
                    if attempt < int(self.limits.max_json_retries):
                        current_messages = build_repair_messages(messages, res.text, err_text)
                        continue
                    break
        raise AllCandidatesFailed(f"Role '{role}' failed to return valid JSON on all candidates: " + " | ".join(errors[-4:]))
