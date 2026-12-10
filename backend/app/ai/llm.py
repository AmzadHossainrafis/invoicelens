"""Gemini client: structured JSON output, temperature 0, timeouts, retries with backoff.

When Gemini fails and ANTHROPIC_API_KEY is set, the request goes to the fallback model
(Anthropic Claude, see fallback.py) instead of failing the document."""
import json
import logging
import random
import threading
import time

from ..config import settings
from ..metrics import count, count_tokens
from . import fallback

_client = None
_client_lock = threading.Lock()
log = logging.getLogger("invoicelens.llm")
RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class LLMError(Exception):
    def __init__(self, message: str = "", reason: str = "api_error"):
        super().__init__(message)
        self.reason = reason  # why Gemini failed: a fixed label for metrics and alerts


class QuotaExhausted(LLMError):
    """The API quota won't reset for a long time (e.g. the free tier's daily limit):
    retrying now only wastes time, so the document fails at once with a clear message."""

    def __init__(self, message: str = ""):
        super().__init__(message, reason="quota_exhausted")


class GeminiNotConfigured(RuntimeError):
    """No GEMINI_API_KEY. A RuntimeError, as before, when there is no fallback either."""
    reason = "not_configured"


LONG_QUOTA_WAIT_S = 120


def quota_retry_seconds(e) -> float | None:
    """Server-suggested wait of a 429 (google.rpc.RetryInfo, e.g. "64712s"), if any."""
    try:
        for d in (e.details or {}).get("error", {}).get("details", []):
            if str(d.get("@type", "")).endswith("RetryInfo"):
                return float(str(d.get("retryDelay", "")).rstrip("s"))
    except (AttributeError, TypeError, ValueError):
        pass
    return None


def _quota_message(wait_s: float) -> str:
    when = f"{wait_s / 3600:.0f} h" if wait_s >= 5400 else f"{wait_s / 60:.0f} min"
    return f"Gemini API quota exhausted; it resets in about {when}. Use Reprocess after that."


def client():
    """One shared client per process. Chunks run in a thread pool, so creation is locked: with
    SDK 3.x a racing duplicate Client is garbage-collected and its __del__ closes the HTTP pool
    under a request that is still using it ("client has been closed")."""
    global _client
    if _client is not None:
        return _client
    with _client_lock:
        if _client is not None:
            return _client
        from google import genai
        from google.genai import types
        if not settings.gemini_api_key:
            raise GeminiNotConfigured("GEMINI_API_KEY is not set")
        _client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(
                timeout=settings.gemini_timeout_s * 1000,  # a hung request must never block a worker
                # SDK 3.x retries internally by default; retrying is done here instead, where a
                # quota that resets in hours is told apart from a momentary rate limit
                retry_options=types.HttpRetryOptions(attempts=1)))
    return _client


def _config(schema: dict):
    from google.genai import types
    return types.GenerateContentConfig(
        temperature=0,
        response_mime_type="application/json",
        response_schema=schema,
        # extraction is reading, not reasoning: thinking adds latency (up to 100 s seen) and cost
        thinking_config=types.ThinkingConfig(thinking_budget=settings.gemini_thinking_budget),
    )


def generate_json(prompt, schema: dict, max_retries: int | None = None, kind: str | None = None) -> dict:
    """prompt: a string, or a list of parts (text and images) for vision requests.
    Gemini first; if it fails and a fallback model is configured, the fallback answers.
    kind: the label of this request in metrics and logs."""
    kind = kind or ("extract" if isinstance(prompt, str) else "vision")
    use_fallback = fallback.enabled()
    if max_retries is None:
        max_retries = settings.gemini_attempts_before_fallback if use_fallback else 5
    try:
        return _gemini_json(prompt, schema, kind, max_retries)
    except (LLMError, GeminiNotConfigured) as e:
        if not use_fallback:
            count("gemini_failures", kind=kind, reason=getattr(e, "reason", "api_error"), fallback="off")
            raise
        return _fallback_json(prompt, schema, kind, e)


def _fallback_json(prompt, schema: dict, kind: str, gemini_error: Exception) -> dict:
    """Send the request Gemini could not answer to the fallback model. If that fails too, the
    original Gemini error is raised, so the document fails or retries exactly as before."""
    reason = getattr(gemini_error, "reason", "api_error")
    log.warning("Gemini failed (%s: %s); sending the %s request to %s",
                reason, gemini_error, kind, settings.fallback_model)
    try:
        out, usage = fallback.generate_json(prompt, schema)
    except fallback.FallbackError as fe:
        count("gemini_failures", kind=kind, reason=reason, fallback="failed")
        log.error("Fallback model failed too: %s", fe)
        raise gemini_error from fe
    count("gemini_failures", kind=kind, reason=reason, fallback="ok")
    count_tokens("anthropic", kind, settings.fallback_model,
                 {"input": usage.input_tokens + (usage.cache_read_input_tokens or 0)
                  + (usage.cache_creation_input_tokens or 0),
                  "output": usage.output_tokens})
    log.info("%s answered the %s request (%s input, %s output tokens)", settings.fallback_model, kind,
             usage.input_tokens, usage.output_tokens,
             extra={"provider": "anthropic", "kind": kind, "gemini_failure": reason})
    return out


def _gemini_json(prompt, schema: dict, kind: str, max_retries: int) -> dict:
    import httpx
    from google.genai import errors

    for attempt in range(max_retries):
        last = attempt == max_retries - 1
        try:
            resp = client().models.generate_content(
                model=settings.gemini_model, contents=prompt, config=_config(schema))
            # billed even when the answer then proves unusable, so counted before it is parsed
            count_tokens("gemini", kind, settings.gemini_model, getattr(resp, "usage_metadata", None))
            if not resp.text:
                raise LLMError("Gemini returned an empty response")
            out = json.loads(resp.text)
            count("gemini_requests", kind=kind, outcome="ok")
            return out
        except errors.APIError as e:
            code = getattr(e, "code", None)
            count("gemini_requests", kind=kind, outcome="rate_limited" if code == 429 else "api_error")
            if code == 429 and (wait := quota_retry_seconds(e) or 0) > LONG_QUOTA_WAIT_S:
                count("gemini_requests", kind=kind, outcome="quota_exhausted")
                raise QuotaExhausted(_quota_message(wait)) from e
            if code in RETRYABLE_STATUS and not last:
                _backoff(attempt, f"Gemini {code}")
                continue
            raise LLMError(f"Gemini API error {code}: {(getattr(e, 'message', None) or str(e))[:300]}",
                           reason="rate_limited" if code == 429 else "api_error") from e
        except (httpx.TimeoutException, httpx.TransportError) as e:
            count("gemini_requests", kind=kind,
                  outcome="timeout" if isinstance(e, httpx.TimeoutException) else "network_error")
            if not last:
                _backoff(attempt, f"Gemini network error ({type(e).__name__})")
                continue
            raise LLMError(f"Gemini unreachable: {type(e).__name__}",
                           reason="timeout" if isinstance(e, httpx.TimeoutException) else "network_error") from e
        except (json.JSONDecodeError, LLMError) as e:
            count("gemini_requests", kind=kind, outcome="invalid_response")
            if not last:
                continue
            raise LLMError(f"Gemini returned invalid JSON: {e}", reason="invalid_response") from e
    raise LLMError("Gemini retries exhausted")


def _backoff(attempt: int, why: str) -> None:
    wait = min(60, 2 ** attempt * 4) + random.random()  # exponential backoff + jitter
    log.warning("%s (attempt %d), retrying in %.0fs", why, attempt + 1, wait)
    time.sleep(wait)
