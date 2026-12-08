"""Fallback model: Anthropic Claude, used when Gemini fails.

llm.generate_json() calls Gemini first. When Gemini cannot answer (quota used up, API or
network error, timeout, unusable answer, or no Gemini key), the same request goes here: the
same prompt, the same page images, and the same JSON schema, so everything after extraction
(grounding, validation, cross-checks) works unchanged.

Off unless ANTHROPIC_API_KEY is set. Embeddings have no fallback: Anthropic has no embedding
API, and semantic search already copes with an embedding outage (keyword results meanwhile,
embeddings filled in later by the maintenance loop).
"""
import base64
import json
import logging
import threading

from ..config import settings

log = logging.getLogger("invoicelens.fallback")
_client = None
_client_lock = threading.Lock()
MAX_TOKENS = 16_000  # invoices with many line items need room; JSON cut short is useless


class FallbackError(Exception):
    pass


def enabled() -> bool:
    return bool(settings.anthropic_api_key)


def client():
    """One shared client per process (chunks are extracted from a thread pool)."""
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is None:
            import anthropic
            _client = anthropic.Anthropic(api_key=settings.anthropic_api_key,
                                          timeout=float(settings.fallback_timeout_s),
                                          max_retries=2)  # the SDK retries 429, 5xx and network errors
    return _client


def to_json_schema(schema: dict) -> dict:
    """Gemini's response schema -> JSON Schema for Claude's structured outputs.

    Gemini marks optional values with "nullable": true; JSON Schema says the same with anyOf
    [type, null]. Structured outputs need additionalProperties: false on every object. Every
    property is made required: a value Claude can't find comes back as null, never left out,
    which is what the extraction code expects from Gemini as well.
    """
    out = {k: v for k, v in schema.items() if k not in ("nullable", "properties", "items", "required")}
    if schema.get("type") == "object":
        props = schema.get("properties", {})
        out["properties"] = {k: to_json_schema(v) for k, v in props.items()}
        out["required"] = list(props)
        out["additionalProperties"] = False
    if "items" in schema:
        out["items"] = to_json_schema(schema["items"])
    if schema.get("nullable"):
        return {"anyOf": [out, {"type": "null"}]}
    return out


def to_content(prompt) -> list[dict]:
    """A Gemini prompt (a string, or a list of strings and image Parts) -> Claude content blocks."""
    parts = [prompt] if isinstance(prompt, str) else prompt
    blocks = []
    for p in parts:
        if isinstance(p, str):
            blocks.append({"type": "text", "text": p})
            continue
        blob = getattr(p, "inline_data", None)
        if blob is None or not blob.data:
            raise FallbackError(f"Unsupported prompt part for the fallback model: {type(p).__name__}")
        blocks.append({"type": "image", "source": {
            "type": "base64", "media_type": blob.mime_type or "image/jpeg",
            "data": base64.standard_b64encode(blob.data).decode("ascii")}})
    return blocks


def generate_json(prompt, schema: dict) -> tuple[dict, object]:
    """One structured-output request to Claude. Returns (parsed JSON, usage).
    Raises FallbackError for anything that leaves no usable answer."""
    import anthropic

    try:
        resp = client().messages.create(
            model=settings.fallback_model,
            max_tokens=MAX_TOKENS,
            # extraction is reading, not reasoning: like Gemini (thinking_budget=0), no thinking
            thinking={"type": "disabled"},
            output_config={"format": {"type": "json_schema", "schema": to_json_schema(schema)}},
            messages=[{"role": "user", "content": to_content(prompt)}],
        )
    except anthropic.RateLimitError as e:  # still rate limited after the SDK's retries
        raise FallbackError(f"Claude rate limited (429): {e.message}") from e
    except anthropic.APIStatusError as e:
        raise FallbackError(f"Claude API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:  # includes APITimeoutError
        raise FallbackError(f"Claude unreachable: {type(e).__name__}") from e

    if resp.stop_reason == "refusal":
        raise FallbackError("Claude declined the request")
    if resp.stop_reason == "max_tokens":
        raise FallbackError(f"Claude's answer was cut off at {MAX_TOKENS} tokens")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text), resp.usage
    except json.JSONDecodeError as e:
        raise FallbackError(f"Claude returned invalid JSON: {e}") from e
