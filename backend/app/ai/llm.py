"""Gemini client: structured JSON output, temperature 0, retry on rate limits."""
import json
import logging
import random
import time

from ..config import settings

_client = None
log = logging.getLogger("invoicelens.llm")


def client():
    global _client
    if _client is None:
        from google import genai
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        _client = genai.Client(api_key=settings.gemini_api_key)
    return _client


class LLMError(Exception):
    pass


def generate_json(prompt: str, schema: dict, max_retries: int = 5) -> dict:
    from google.genai import errors, types

    cfg = types.GenerateContentConfig(
        temperature=0,
        response_mime_type="application/json",
        response_schema=schema,
    )
    for attempt in range(max_retries):
        try:
            resp = client().models.generate_content(
                model=settings.gemini_model, contents=prompt, config=cfg)
            return json.loads(resp.text)
        except errors.APIError as e:
            code = getattr(e, "code", None)
            if code in (429, 500, 503) and attempt < max_retries - 1:
                wait = min(60, 2 ** attempt * 4) + random.random()  # backoff + jitter
                log.warning("Gemini %s (attempt %d/%d), retrying in %.0fs", code, attempt + 1, max_retries, wait)
                time.sleep(wait)
                continue
            raise LLMError(f"Gemini API error {code}: {e}") from e
        except json.JSONDecodeError as e:
            if attempt < max_retries - 1:
                continue
            raise LLMError(f"Gemini returned invalid JSON: {e}") from e
    raise LLMError("Gemini retries exhausted")
