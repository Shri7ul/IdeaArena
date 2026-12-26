"""Router tests: JSON parsing, cooldown/retry-after, fallback, caps, model discovery."""

from __future__ import annotations

import json

import pytest
from pydantic import BaseModel

from conftest import (
    FakeClock,
    FakeCompletion,
    FakeResponse,
    make_router_config,
    ok_json,
    ok_response,
)
from ideaarena.config import Config, Limits, ProviderConfig, Redactor, RoleConfig
from ideaarena.keys import KeyPool
from ideaarena.router import (
    AllCandidatesFailed,
    BudgetExceeded,
    JsonParseError,
    ModelChoice,
    PaidModelError,
    Router,
    extract_json,
    fetch_all_models,
    is_chat_model,
    parse_retry_after,
    resolve_role_models,
)


class Simple(BaseModel):
    x: int


class FakeRateLimit(Exception):
    def __init__(self, retry_after=None, message="rate limit exceeded"):
        super().__init__(message)
        self.status_code = 429
        if retry_after is not None:
            self.headers = {"retry-after": str(retry_after)}


class FakeTimeout(Exception):
    pass


class FakeNotFound(Exception):
    status_code = 404


class FakeAuth(Exception):
    status_code = 401


class FakeCredits(Exception):
    def __init__(self, message="This request requires more credits, or fewer max_tokens. You can only afford 818."):
        super().__init__(message)
        self.status_code = 402


def _router(keys, handler, cfg=None, clock=None, models=None, resolved=None):
    cfg = cfg or make_router_config()
    clock = clock or FakeClock()
    pool = KeyPool(keys, clock=clock)
    models = models or {"groq": ["m1", "m1b"], "openrouter": ["m2:free"]}
    resolved = resolved or {
        "builder_user_value": ModelChoice("groq", "m1"),
        "critic_judge": ModelChoice("openrouter", "m2:free"),
    }
    comp = FakeCompletion(handler)
    router = Router(cfg, pool, models, resolved, completion_fn=comp)
    return router, comp, pool, clock


# ---------------------------------------------------------------------------
# JSON parsing
# ---------------------------------------------------------------------------

def test_extract_json_handles_fences_prose_and_nesting():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure, here it is: {"a": {"b": [1, 2, 3]}} done!') == {"a": {"b": [1, 2, 3]}}
    assert extract_json('Result:\n[{"x": 1}, {"x": 2}]') == [{"x": 1}, {"x": 2}]
    assert extract_json('prefix {"text": "braces } inside"} suffix') == {"text": "braces } inside"}


def test_extract_json_rejects_garbage():
    with pytest.raises(JsonParseError):
        extract_json("")
    with pytest.raises(JsonParseError):
        extract_json("no json here at all")


def test_extract_json_rejects_truncated_object_instead_of_inner_array():
    truncated = (
        '{"decisions": [{"objection_id": "r1-judge-1", "decision": "accept", "reason": "x", "resolved": false}], '
        '"updated_idea": {"title": "x'
    )
    with pytest.raises(JsonParseError):
        extract_json(truncated)


def test_extract_json_falls_back_to_object_after_bracket_prose():
    assert extract_json('See [note] then {"ok": true}') == {"ok": True}


def test_parse_retry_after_sources():
    class H:
        def __init__(self, headers):
            self.headers = headers

    assert parse_retry_after(H({"Retry-After": "12"})) == 12.0
    assert parse_retry_after(H({"retry-after-ms": "1500"})) == 1.5
    assert parse_retry_after(Exception("Rate limited, please retry after 20 seconds")) == 20.0
    assert parse_retry_after(Exception("Please try again in 7.5s.")) == 7.5
    assert parse_retry_after(Exception("Please retry in 23.4s")) == 23.4
    assert parse_retry_after(Exception("unknown failure"), default=17.0) == 17.0
    assert parse_retry_after(H({"Retry-After": "9999"}), max_seconds=300) == 300.0


# ---------------------------------------------------------------------------
# 429 cooldown + key rotation
# ---------------------------------------------------------------------------

def test_429_honors_retry_after_and_rotates_then_restores_key():
    clock = FakeClock(1000.0)

    def handler(kw, n):
        if kw["api_key"] == "k1" and clock.t < 1012.0:
            return FakeRateLimit(retry_after=12)
        return ok_response("hello")

    router, comp, pool, _ = _router({"groq": ["k1", "k2"], "openrouter": ["k3"]}, handler, clock=clock)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])

    assert (res.provider, res.model, res.key_index) == ("groq", "m1", 1)
    assert [c["api_key"] for c in comp.calls] == ["k1", "k2"]
    snap = pool.snapshot()
    assert snap["groq"][0]["available"] is False
    assert snap["groq"][0]["cooldown_remaining"] == 12.0
    assert snap["groq"][1]["available"] is True

    # Still cooling: next call must keep using key #1, never key #0.
    router.call_text("builder_user_value", [{"role": "user", "content": "again"}])
    assert comp.calls[-1]["api_key"] == "k2"

    # After retry-after elapses, key #0 is usable again.
    clock.advance(13)
    router.call_text("builder_user_value", [{"role": "user", "content": "later"}])
    assert comp.calls[-1]["api_key"] == "k1"
    assert pool.snapshot()["groq"][0]["available"] is True


def test_429_parses_retry_after_from_message():
    clock = FakeClock(500.0)

    def handler(kw, n):
        if kw["api_key"] == "k1":
            return FakeRateLimit(retry_after=None, message="Rate limit reached. Please try again in 7.5s.")
        return ok_response("ok")

    router, comp, pool, _ = _router({"groq": ["k1", "k2"], "openrouter": ["k3"]}, handler, clock=clock)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    assert res.key_index == 1
    assert pool.snapshot()["groq"][0]["cooldown_remaining"] == 7.5


def test_429_on_all_keys_falls_back_to_next_provider():
    clock = FakeClock(1000.0)

    def handler(kw, n):
        if kw["api_base"].startswith("https://groq.test"):
            return FakeRateLimit(retry_after=20)
        return ok_response("from fallback")

    router, comp, pool, _ = _router({"groq": ["k1", "k2"], "openrouter": ["k3"]}, handler, clock=clock)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])

    assert (res.provider, res.model) == ("openrouter", "m2:free")
    assert [c["api_key"] for c in comp.calls] == ["k1", "k2", "k3"]
    snap = pool.snapshot()
    assert snap["groq"][0]["available"] is False and snap["groq"][1]["available"] is False
    assert snap["groq"][0]["cooldown_remaining"] == 20.0


def test_auth_error_cools_key_and_tries_next_key():
    clock = FakeClock(1000.0)

    def handler(kw, n):
        if kw["api_key"] == "bad":
            return FakeAuth("invalid api key")
        return ok_response("ok")

    router, comp, pool, _ = _router({"groq": ["bad", "good"], "openrouter": ["k3"]}, handler, clock=clock)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    assert res.key_index == 1
    assert pool.snapshot()["groq"][0]["available"] is False


# ---------------------------------------------------------------------------
# Timeout / model unavailable / budget / caps
# ---------------------------------------------------------------------------

def test_timeout_retries_limited_then_falls_back():
    def handler(kw, n):
        if kw["api_base"].startswith("https://groq.test"):
            return FakeTimeout("Read timed out")
        return ok_response("fallback ok")

    router, comp, pool, _ = _router({"groq": ["k1", "k2"], "openrouter": ["k3"]}, handler)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])

    assert (res.provider, res.model) == ("openrouter", "m2:free")
    # Two limited attempts on the primary model, then one success on the fallback.
    assert len(comp.calls) == 3
    assert sum(1 for c in comp.calls if c["api_base"].startswith("https://groq.test")) == 2


def test_model_unavailable_moves_on_without_retrying_same_model():
    def handler(kw, n):
        if kw["api_base"].startswith("https://groq.test"):
            return FakeNotFound("model is no longer available")
        return ok_response("ok")

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["k3"]}, handler)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    assert res.model == "m2:free"
    assert len(comp.calls) == 2


def test_credits_error_on_one_key_falls_back_to_next_key_of_same_model():
    def handler(kw, n):
        if kw["api_key"] == "k1":
            return FakeCredits()
        return ok_response("ok from second key")

    router, comp, pool, _ = _router({"groq": ["k1", "k2"], "openrouter": ["k3"]}, handler)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    assert (res.provider, res.model, res.key_index) == ("groq", "m1", 1)
    assert len(comp.calls) == 2
    assert router.disabled_candidates == set()


def test_model_unavailable_on_one_key_tries_next_key_before_disabling():
    def handler(kw, n):
        if kw["api_key"] == "k1":
            return FakeNotFound("This model is no longer available to new users")
        return ok_response("ok from second key")

    router, comp, pool, _ = _router({"groq": ["k1", "k2"], "openrouter": ["k3"]}, handler)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    assert (res.provider, res.model, res.key_index) == ("groq", "m1", 1)
    assert router.disabled_candidates == set()


def test_insufficient_credits_falls_back_without_retry_and_disables_model():
    cfg = make_router_config(max_json_retries=2)

    def handler(kw, n):
        if kw["api_base"].startswith("https://groq.test"):
            return FakeCredits()
        return ok_response("fallback ok")

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["k3"]}, handler, cfg=cfg)
    res = router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    assert res.model == "m2:free"
    assert len(comp.calls) == 2  # one failed primary + one fallback, no retry on 402

    router.call_text("builder_user_value", [{"role": "user", "content": "again"}])
    assert len(comp.calls) == 3  # disabled model is skipped on later calls
    assert comp.calls[-1]["api_base"].startswith("https://openrouter.test")


def test_call_budget_cap_raises_budget_exceeded():
    cfg = make_router_config(max_calls=2)

    def handler(kw, n):
        return FakeRateLimit(retry_after=5)

    router, comp, pool, _ = _router(
        {"groq": ["k1", "k2", "k3"], "openrouter": ["k4"]}, handler, cfg=cfg
    )
    with pytest.raises(BudgetExceeded):
        router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    assert router.calls_used == 2
    assert len(comp.calls) == 2


def test_max_tokens_and_timeout_and_single_attempt_flags():
    cfg = make_router_config(max_tokens=123, timeout=9.0)

    def handler(kw, n):
        return ok_response("ok")

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["k3"]}, handler, cfg=cfg)
    router.call_text("builder_user_value", [{"role": "user", "content": "hi"}], max_tokens=99999)
    call = comp.calls[0]
    assert call["max_tokens"] == 123
    assert call["timeout"] == 9.0
    assert call["num_retries"] == 0
    assert call["api_key"] == "k1"
    assert call["api_base"] == "https://groq.test/openai/v1"

    router.call_text("builder_user_value", [{"role": "user", "content": "hi"}], max_tokens=40)
    assert comp.calls[1]["max_tokens"] == 40


# ---------------------------------------------------------------------------
# JSON repair / schema validation / fallback
# ---------------------------------------------------------------------------

def test_json_repair_retry_then_success():
    def handler(kw, n):
        if n == 1:
            return ok_response("sorry, not json at all")
        return ok_json({"x": 5})

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["k3"]}, handler)
    parsed, res = router.call_json("builder_user_value", [{"role": "user", "content": "hi"}], Simple)

    assert parsed.x == 5
    assert router.calls_used == 2
    assert res.model == "m1"
    repair_msg = comp.calls[1]["messages"][-1]["content"]
    assert "not valid" in repair_msg
    assert "sorry, not json at all" in comp.calls[1]["messages"][-2]["content"]


def test_schema_validation_error_triggers_repair():
    def handler(kw, n):
        if n == 1:
            return ok_json({"x": "not-an-int"})
        return ok_json({"x": 9})

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["k3"]}, handler)
    parsed, _ = router.call_json("builder_user_value", [{"role": "user", "content": "hi"}], Simple)
    assert parsed.x == 9
    assert router.calls_used == 2


def test_json_repair_exhausted_falls_back_to_next_candidate():
    cfg = make_router_config(max_json_retries=1)

    def handler(kw, n):
        if kw["api_base"].startswith("https://groq.test"):
            return ok_response("still not json")
        return ok_json({"x": 7})

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["k3"]}, handler, cfg=cfg)
    parsed, res = router.call_json("builder_user_value", [{"role": "user", "content": "hi"}], Simple)

    assert parsed.x == 7
    assert (res.provider, res.model) == ("openrouter", "m2:free")
    # 1 initial + 1 repair retry on primary, then 1 success on fallback.
    assert router.calls_used == 3


def test_all_candidates_failed_error_redacts_keys():
    cfg = make_router_config(max_calls=30)

    def handler(kw, n):
        return RuntimeError(f"upstream exploded with {kw['api_key']}")

    router, comp, pool, _ = _router(
        {"groq": ["SUPERSECRETKEY123"], "openrouter": ["OTHERSECRET456"]}, handler, cfg=cfg
    )
    with pytest.raises(AllCandidatesFailed) as excinfo:
        router.call_text("builder_user_value", [{"role": "user", "content": "hi"}])
    text = str(excinfo.value)
    assert "SUPERSECRETKEY123" not in text
    assert "OTHERSECRET456" not in text
    assert "[redacted]" in text
    assert "SUPERSECRETKEY123" not in json.dumps(router.call_log)
    assert "SUPERSECRETKEY123" not in json.dumps(pool.snapshot())


def test_redactor_masks_key_shapes():
    red = Redactor(["mysecretvalue"])
    out = red("key=mysecretvalue other AIza" + "A" * 30 + " gsk_" + "b" * 24)
    assert "mysecretvalue" not in out
    assert "AIza" not in out
    assert "gsk_" not in out


# ---------------------------------------------------------------------------
# Model discovery + role resolution
# ---------------------------------------------------------------------------

def _discovery_config():
    limits = Limits(max_tokens_per_call=500, max_calls_per_run=20, request_timeout_seconds=10)
    providers = {
        "openrouter": ProviderConfig(
            "openrouter", "OPENROUTER_KEYS", "https://openrouter.test/api/v1", "https://openrouter.test/api/v1/models", 10
        ),
        "groq": ProviderConfig("groq", "GROQ_KEYS", "https://groq.test/openai/v1", "https://groq.test/openai/v1/models", 10),
        "gemini": ProviderConfig(
            "gemini", "GEMINI_KEYS", "https://gemini.test/v1beta", "https://gemini.test/v1beta/models", 10
        ),
    }
    roles = {
        "a": RoleConfig("a", "groq", ["openai/gpt-oss-120b"]),
        "b": RoleConfig("b", "groq", ["openai/gpt-oss"]),
        "c": RoleConfig("c", "gemini", ["gemini-2.5-flash-lite"]),
        "d": RoleConfig("d", "openrouter", ["openai/gpt-4.1-mini:free"]),
        "e": RoleConfig("e", "openrouter", ["openai/gpt-4.1-mini:free", "anthropic/claude-x:free"]),
        "f": RoleConfig("f", "openrouter", ["does-not-exist"]),
    }
    return Config(limits=limits, providers=providers, roles=roles)


def test_fetch_live_models_filters_and_cools_on_429():
    clock = FakeClock(1000.0)
    pool = KeyPool({"openrouter": ["or1"], "groq": ["bad", "good"], "gemini": ["gm1"]}, clock=clock)
    seen = []

    def fake_get(url, headers=None, params=None, timeout=None):
        seen.append((url, headers or {}, params or {}))
        if "openrouter.test" in url:
            return FakeResponse(
                200,
                {
                    "data": [
                        {"id": "openai/gpt-4.1-mini", "pricing": {"prompt": "0.0000004", "completion": "0.0000016"}},
                        {"id": "openai/gpt-4.1-mini:batch", "pricing": {"prompt": "0.0000004", "completion": "0.0000016"}},
                        {"id": "openai/gpt-4.1-mini:free", "pricing": {"prompt": "0", "completion": "0"}},
                        {"id": "meta-llama/llama-guard-4-12b:free", "pricing": {"prompt": "0", "completion": "0"}},
                        {"id": "anthropic/claude-x:free", "pricing": {"prompt": "0", "completion": "0"}},
                        {"id": "mistralai/mistral-small:free", "pricing": {"prompt": "0", "completion": "0"}},
                        {"id": "bad/priced-free:free", "pricing": {"prompt": "0", "completion": "0.000001"}},
                    ]
                },
            )
        if "groq.test" in url:
            if headers.get("Authorization") == "Bearer bad":
                return FakeResponse(429, {}, headers={"retry-after": "9"})
            return FakeResponse(
                200,
                {
                    "data": [
                        {"id": "whisper-large-v3"},
                        {"id": "openai/gpt-oss-120b"},
                        {"id": "qwen/qwen3.8-27b"},
                        {"id": "openai/gpt-oss-20b"},
                    ]
                },
            )
        if "gemini.test" in url:
            return FakeResponse(
                200,
                {
                    "models": [
                        {"name": "models/gemini-2.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/gemini-2.5-flash-preview-tts", "supportedGenerationMethods": ["generateContent"]},
                        {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]},
                    ]
                },
            )
        return FakeResponse(404, {})

    cfg = _discovery_config()
    catalog = fetch_all_models(cfg, pool, http_get=fake_get)
    models, warnings = catalog.models, catalog.warnings

    assert models["groq"] == ["whisper-large-v3", "openai/gpt-oss-120b", "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]
    # OpenRouter: only zero-priced ':free' models are allowed; paid/blocked ids are excluded.
    assert models["openrouter"] == [
        "openai/gpt-4.1-mini:free",
        "meta-llama/llama-guard-4-12b:free",
        "anthropic/claude-x:free",
        "mistralai/mistral-small:free",
    ]
    assert "openai/gpt-4.1-mini" in catalog.paid_models["openrouter"]
    assert "openai/gpt-4.1-mini:batch" in catalog.paid_models["openrouter"]
    assert "bad/priced-free:free" in catalog.paid_models["openrouter"]
    assert "openai/gpt-4.1-mini:free" not in catalog.paid_models["openrouter"]
    assert models["gemini"] == ["gemini-2.5-flash-lite", "gemini-2.5-flash-preview-tts"]
    assert is_chat_model("gemini", "gemini-2.5-flash-preview-tts") is False
    # First Groq key hit 429 and was cooled for retry-after; second key succeeded.
    assert pool.snapshot()["groq"][0]["available"] is False
    assert pool.snapshot()["groq"][0]["cooldown_remaining"] == 9.0
    assert any("rate limited" in w for w in warnings)
    assert is_chat_model("openrouter", "openai/gpt-4.1-mini") is True
    assert is_chat_model("openrouter", "openai/gpt-4.1-mini:batch") is False
    assert is_chat_model("openrouter", "meta-llama/llama-guard-4-12b:free") is False
    assert is_chat_model("openrouter", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free") is True
    assert is_chat_model("gemini", "gemini-omni-flash-preview") is False
    assert is_chat_model("groq", "whisper-large-v3") is False

    resolved, rw = resolve_role_models(cfg, pool, models, paid_models=catalog.paid_models)
    assert resolved["a"] == ModelChoice("groq", "openai/gpt-oss-120b")
    assert resolved["b"] == ModelChoice("groq", "openai/gpt-oss-20b")  # distinct from role a
    assert resolved["c"] == ModelChoice("gemini", "gemini-2.5-flash-lite")
    assert resolved["d"] == ModelChoice("openrouter", "openai/gpt-4.1-mini:free")
    assert resolved["e"] == ModelChoice("openrouter", "anthropic/claude-x:free")  # skips duplicate
    assert resolved["f"].provider == "openrouter" and resolved["f"].model in {
        "mistralai/mistral-small:free",
        "anthropic/claude-x:free",
        "openai/gpt-4.1-mini:free",
    }
    # Every resolved model is unique across roles where enough live models exist.
    assert len({(m.provider, m.model) for m in resolved.values()}) == len(resolved)
    # No resolved OpenRouter model is ever paid.
    assert all(m.model.endswith(":free") for m in resolved.values() if m.provider == "openrouter")


def test_fetch_skips_providers_without_keys():
    cfg = _discovery_config()
    pool = KeyPool({"openrouter": ["or1"]})
    catalog = fetch_all_models(cfg, pool, http_get=lambda *a, **k: FakeResponse(200, {"data": []}))
    models, warnings = catalog.models, catalog.warnings
    assert "groq" not in models and "gemini" not in models
    assert any("no API keys" in w for w in warnings)
    resolved, rw = resolve_role_models(
        cfg,
        pool,
        {
            "openrouter": [
                "openai/gpt-4.1-mini:free",
                "anthropic/claude-x:free",
                "mistralai/mistral-small:free",
                "meta-llama/llama-3.3-70b-instruct:free",
                "qwen/qwen4-35b-a3b:free",
                "z-ai/glm-5.3:free",
            ]
        },
    )
    # Roles assigned to missing providers fall back to an available provider.
    assert resolved["a"].provider == "openrouter"
    assert resolved["c"].provider == "openrouter"
    assert len({(m.provider, m.model) for m in resolved.values()}) == len(resolved)
    assert all(m.model.endswith(":free") for m in resolved.values())


def test_openrouter_paid_config_pick_fails_loudly():
    cfg = _discovery_config()
    cfg.roles["d"] = RoleConfig("d", "openrouter", ["openai/gpt-4.1-mini"])
    pool = KeyPool({"openrouter": ["or1"]})
    paid = {"openrouter": {"openai/gpt-4.1-mini", "openai/gpt-4.1-mini:batch", "x-ai/grok-4.3"}}
    with pytest.raises(PaidModelError) as excinfo:
        resolve_role_models(cfg, pool, {"openrouter": ["openai/gpt-4.1-mini:free"]}, paid_models=paid)
    msg = str(excinfo.value)
    assert "role 'd'" in msg and "openai/gpt-4.1-mini" in msg and ":free" in msg

    # A prefix/glob pattern that would pick a paid model also fails loudly.
    cfg.roles["d"] = RoleConfig("d", "openrouter", ["openai/gpt-4.1"])
    with pytest.raises(PaidModelError):
        resolve_role_models(cfg, pool, {"openrouter": ["openai/gpt-4.1-mini:free"]}, paid_models=paid)

    # A non-OpenRouter role may use the same model id on its own provider (e.g. Groq gpt-oss).
    cfg.roles["d"] = RoleConfig("d", "openrouter", ["openai/gpt-4.1-mini:free"])
    cfg.roles["c"] = RoleConfig("c", "groq", ["x-ai/grok-4.3"])
    resolved, _ = resolve_role_models(
        cfg,
        pool,
        {"groq": ["x-ai/grok-4.3"], "openrouter": ["openai/gpt-4.1-mini:free"]},
        paid_models=paid,
    )
    assert resolved["c"] == ModelChoice("groq", "x-ai/grok-4.3")


def test_router_rejects_paid_openrouter_resolved_model():
    cfg = make_router_config()
    pool = KeyPool({"groq": ["k1"], "openrouter": ["o1"]})
    with pytest.raises(PaidModelError):
        Router(
            cfg,
            pool,
            {"groq": ["m1"], "openrouter": ["x-ai/grok-4.3"]},
            {"critic_judge": ModelChoice("openrouter", "x-ai/grok-4.3")},
            completion_fn=lambda **kw: ok_response("ok"),
        )


def test_openrouter_requests_disable_reasoning_and_daily_quota_cools_key():
    class DailyQuota(Exception):
        status_code = 429

        def __init__(self):
            super().__init__(
                "Rate limit exceeded: free-models-per-day. Add 10 credits to unlock more free requests."
            )

    def handler(kw, n):
        if kw["api_key"] == "o1":
            return DailyQuota()
        return ok_response("free ok")

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["o1", "o2"]}, handler)
    res = router.call_text("critic_judge", [{"role": "user", "content": "hi"}])

    assert (res.provider, res.model, res.key_index) == ("openrouter", "m2:free", 1)
    assert comp.calls[0]["extra_body"] == {"reasoning": {"enabled": False}}
    snap = pool.snapshot()
    assert snap["openrouter"][0]["available"] is False
    assert snap["openrouter"][0]["cooldown_remaining"] == 300.0
    assert snap["openrouter"][1]["available"] is True


def test_openrouter_upstream_rate_limit_disables_model_without_cooling_key():
    class UpstreamRateLimit(Exception):
        status_code = 429

        def __init__(self):
            super().__init__("Provider returned error - m2:free is temporarily rate-limited upstream.")

    clock = FakeClock(1000.0)

    def handler(kw, n):
        if kw["model"] == "openrouter/m2:free":
            return UpstreamRateLimit()
        return ok_response("fallback ok")

    router, comp, pool, _ = _router({"groq": ["k1"], "openrouter": ["o1"]}, handler, clock=clock)
    res = router.call_text("critic_judge", [{"role": "user", "content": "hi"}])
    assert (res.provider, res.model) == ("groq", "m1")
    assert ModelChoice("openrouter", "m2:free") in router.disabled_candidates
    assert pool.snapshot()["openrouter"][0]["available"] is True
    assert pool.snapshot()["openrouter"][0]["cooldown_remaining"] == 0.0
