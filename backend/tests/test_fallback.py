"""Fallback model: when Gemini fails, the same request goes to Anthropic Claude."""
import base64
import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest
from anthropic.types import Message, TextBlock, Usage
from google.genai import errors, types

from app import metrics
from app.ai import extractor, fallback, llm
from app.ai.extractor import INVOICE_SCHEMA
from app.ai.sheet_extractor import MAPPING_SCHEMA
from app.config import settings

ANSWER = {"invoices": [{"page_start": 1, "page_end": 1, "invoice_number": "F-1", "invoice_date": None,
                        "supplier_name": "Acme", "customer_name": None, "subtotal": 100.0, "tax": 15.0,
                        "total": 115.0, "currency": "USD", "line_items": [],
                        "confidence": {f: 0.9 for f in extractor.FIELDS}}]}
REQ = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
REAL_GEMINI_CLIENT = llm.client


def claude_message(text: str, stop_reason: str = "end_turn", input_tokens=800, output_tokens=120) -> Message:
    return Message.model_construct(
        id="msg_test", type="message", role="assistant", model=settings.fallback_model,
        content=[TextBlock.model_construct(type="text", text=text, citations=None)],
        stop_reason=stop_reason, stop_sequence=None,
        usage=Usage.model_construct(input_tokens=input_tokens, output_tokens=output_tokens,
                                    cache_read_input_tokens=None, cache_creation_input_tokens=None))


def gemini_error(code: int, delay: str | None = None) -> errors.APIError:
    err = {"code": code, "message": "failure", "status": "UNAVAILABLE"}
    if delay:
        err.update(status="RESOURCE_EXHAUSTED", details=[{"@type": "type.googleapis.com/google.rpc.RetryInfo",
                                                          "retryDelay": delay}])
    return errors.APIError(code, {"error": err})


@pytest.fixture
def setup(monkeypatch):
    """Gemini that fails as told, Claude that answers as told; records every call."""
    from app.jobs import redis_conn
    redis_conn().delete(metrics.COUNTERS_KEY)
    st = SimpleNamespace(gemini_calls=0, gemini=lambda: (_ for _ in ()).throw(gemini_error(503)),
                         claude_calls=[], claude=lambda: claude_message(json.dumps(ANSWER)), sleeps=[])

    def generate_content(**_):
        st.gemini_calls += 1
        return st.gemini()

    def create(**kw):
        st.claude_calls.append(kw)
        return st.claude()

    monkeypatch.setattr(settings, "gemini_api_key", "test-gemini-key")
    monkeypatch.setattr(settings, "anthropic_api_key", "test-anthropic-key")
    monkeypatch.setattr(llm, "client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content)))
    monkeypatch.setattr(fallback, "client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(llm.time, "sleep", st.sleeps.append)
    yield st
    redis_conn().delete(metrics.COUNTERS_KEY)


def counter(name: str, **labels) -> int:
    from app.jobs import redis_conn
    field = "|".join([name, *(f"{k}={v}" for k, v in sorted(labels.items()))])
    return int(redis_conn().hget(metrics.COUNTERS_KEY, field) or 0)


# ---------- schema and prompt conversion ----------

def walk(node):
    yield node
    for v in (node.get("properties") or {}).values():
        yield from walk(v)
    for v in node.get("anyOf", []):
        yield from walk(v)
    if "items" in node:
        yield from walk(node["items"])


@pytest.mark.parametrize("schema", [INVOICE_SCHEMA, MAPPING_SCHEMA])
def test_gemini_schema_becomes_strict_json_schema(schema):
    js = fallback.to_json_schema(schema)
    nodes = list(walk(js))
    assert not any("nullable" in n for n in nodes)
    for n in nodes:
        if n.get("type") == "object":  # structured outputs: every object closed, every key present
            assert n["additionalProperties"] is False and n["required"] == list(n["properties"])
    item = js["properties"]["invoices"]["items"] if schema is INVOICE_SCHEMA else js["properties"]["mapping"]
    nullable = item["properties"]["currency"] if schema is INVOICE_SCHEMA else item["properties"]["total"]
    assert nullable == {"anyOf": [{"type": "string"}, {"type": "null"}]}
    assert schema is not INVOICE_SCHEMA or item["properties"]["page_start"] == {"type": "integer"}


def test_vision_prompt_becomes_text_and_image_blocks():
    jpeg = b"\xff\xd8\xff\xe0fake-jpeg"
    blocks = fallback.to_content(["=== PAGE 3 ===", types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"), "Read it"])
    assert [b["type"] for b in blocks] == ["text", "image", "text"]
    assert blocks[1]["source"]["media_type"] == "image/jpeg"
    assert base64.standard_b64decode(blocks[1]["source"]["data"]) == jpeg
    assert fallback.to_content("plain prompt") == [{"type": "text", "text": "plain prompt"}]


# ---------- failing over ----------

def test_gemini_error_fails_over_to_claude(setup):
    out = llm.generate_json("extract these invoices", INVOICE_SCHEMA)
    assert out == ANSWER
    assert setup.gemini_calls == settings.gemini_attempts_before_fallback == 2  # fails over sooner
    (kw,) = setup.claude_calls
    assert kw["model"] == settings.fallback_model == "claude-haiku-5-5"
    assert kw["messages"] == [{"role": "user", "content": [{"type": "text", "text": "extract these invoices"}]}]
    assert kw["output_config"]["format"] == {"type": "json_schema", "schema": fallback.to_json_schema(INVOICE_SCHEMA)}
    assert kw["thinking"] == {"type": "disabled"} and "temperature" not in kw
    assert counter("gemini_failures", kind="extract", reason="api_error", fallback="ok") == 1
    assert counter("llm_tokens", provider="anthropic", kind="extract", model="claude-haiku-5-5", type="input") == 800
    assert counter("llm_tokens", provider="anthropic", kind="extract", model="claude-haiku-5-5", type="output") == 120


def test_quota_exhausted_fails_over_at_once(setup):
    setup.gemini = lambda: (_ for _ in ()).throw(gemini_error(429, "64712s"))
    assert llm.generate_json("x", INVOICE_SCHEMA) == ANSWER
    assert setup.gemini_calls == 1 and not setup.sleeps  # no waiting on a quota that resets in hours
    assert counter("gemini_failures", kind="extract", reason="quota_exhausted", fallback="ok") == 1


@pytest.mark.parametrize("failure,reason", [
    (lambda: (_ for _ in ()).throw(gemini_error(429, "20s")), "rate_limited"),
    (lambda: SimpleNamespace(text="not json", usage_metadata=None), "invalid_response"),
])
def test_failure_reason_is_recorded(setup, failure, reason):
    setup.gemini = failure
    assert llm.generate_json("x", INVOICE_SCHEMA) == ANSWER
    assert counter("gemini_failures", kind="extract", reason=reason, fallback="ok") == 1


def test_no_gemini_key_goes_straight_to_claude(setup, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(llm, "client", REAL_GEMINI_CLIENT)  # raises: no key
    monkeypatch.setattr(llm, "_client", None)
    assert llm.generate_json("x", INVOICE_SCHEMA) == ANSWER
    assert counter("gemini_failures", kind="extract", reason="not_configured", fallback="ok") == 1


def test_successful_gemini_never_calls_claude(setup):
    setup.gemini = lambda: SimpleNamespace(text=json.dumps(ANSWER), usage_metadata=None)
    assert llm.generate_json("x", INVOICE_SCHEMA) == ANSWER
    assert setup.claude_calls == [] and counter("gemini_failures", kind="extract", reason="api_error", fallback="ok") == 0


def test_without_anthropic_key_nothing_changes(setup, monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    with pytest.raises(llm.LLMError):
        llm.generate_json("x", INVOICE_SCHEMA)
    assert setup.gemini_calls == 5 and setup.claude_calls == []  # the usual 5 attempts, no fallback
    assert counter("gemini_failures", kind="extract", reason="api_error", fallback="off") == 1  # still alerted


def test_no_keys_at_all_still_raises_runtime_error(monkeypatch):
    """Unchanged behaviour without a fallback: RQ retries it and the document fails."""
    monkeypatch.setattr(settings, "gemini_api_key", "")
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(llm, "_client", None)
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY is not set"):
        llm.generate_json("x", INVOICE_SCHEMA)


# ---------- the fallback fails too ----------

@pytest.mark.parametrize("claude,why", [
    (lambda: (_ for _ in ()).throw(anthropic.APIConnectionError(request=REQ)), "unreachable"),
    (lambda: (_ for _ in ()).throw(anthropic.APITimeoutError(request=REQ)), "unreachable"),
    (lambda: (_ for _ in ()).throw(anthropic.InternalServerError(
        "overloaded", response=httpx2.Response(500, request=REQ), body=None)), "API error 500"),
    (lambda: (_ for _ in ()).throw(anthropic.RateLimitError(
        "slow down", response=httpx2.Response(429, request=REQ), body=None)), "rate limited"),
    (lambda: claude_message("", stop_reason="refusal"), "declined"),
    (lambda: claude_message('{"invoices": [', stop_reason="max_tokens"), "cut off"),
    (lambda: claude_message("not json"), "invalid JSON"),
])
def test_when_claude_fails_too_the_gemini_error_stands(setup, claude, why, caplog):
    setup.gemini = lambda: (_ for _ in ()).throw(gemini_error(429, "64712s"))
    setup.claude = claude
    with pytest.raises(llm.QuotaExhausted):  # the original error: the document fails as before
        llm.generate_json("x", INVOICE_SCHEMA)
    assert counter("gemini_failures", kind="extract", reason="quota_exhausted", fallback="failed") == 1
    assert why in caplog.text


# ---------- through the extractor ----------

def test_vision_extraction_fails_over_with_the_page_images(setup):
    jpeg = b"\xff\xd8\xff\xe0page-two"
    invs = extractor._extract_vision_chunk([(2, jpeg)])
    assert invs and invs[0]["invoice_number"] == "F-1" and invs[0]["page_start"] == 2  # clamped to the chunk
    content = setup.claude_calls[0]["messages"][0]["content"]
    images = [b for b in content if b["type"] == "image"]
    assert len(images) == 1 and base64.standard_b64decode(images[0]["source"]["data"]) == jpeg
    assert counter("gemini_failures", kind="vision", reason="api_error", fallback="ok") == 1
