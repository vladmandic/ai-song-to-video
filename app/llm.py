"""Shared OpenAI-compatible chat helper (docs/PLAN-2.md: extracted app/llm.py).

Used by analyze (insights + timecodes) and analyze_image (vision). JSON calls
retry up to 3 times on invalid JSON/schema failures, then raise LlmError.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

from openai import OpenAI

from app.config import LlmConfig
from app.logger import log

MAX_RETRIES = 3
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class LlmError(Exception):
    """Raised when the LLM call fails or returns unusable output."""


def image_data_uri(path: Path) -> str:
    """Encode a local image file as a base64 data URI for chat input."""
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


def build_client(llm: LlmConfig) -> OpenAI:
    """Build the OpenAI client; append /v1 when the base URL lacks a version path.

    Keeps `http://localhost:8080` and `http://localhost:8080/v1` interchangeable.
    """
    base = llm.base_url.rstrip("/")
    parsed = urlsplit(base)
    last = parsed.path.rsplit("/", 1)[-1]
    if not re.fullmatch(r"v\d+", last):
        base = f"{base}/v1"
    return OpenAI(base_url=base, api_key=llm.api_key)


def chat(llm: LlmConfig, system: str, prompt: str, images: list[Path] | None = None) -> str:
    """Single chat completion; images (if given) become vision content parts."""
    client = build_client(llm)
    user_content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for img in images or []:
        user_content.append({"type": "image_url", "image_url": {"url": image_data_uri(img)}})
    log.debug(
        "llm: model=%s base=%s prompt=%d chars images=%d",
        llm.model,
        llm.base_url,
        len(prompt),
        len(images or []),
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user_content},
    ]
    response = client.chat.completions.create(
        model=llm.model,
        messages=cast(Any, messages),  # openai TypedDict params vs dynamic dicts
    )
    text = response.choices[0].message.content
    if not text:
        msg = "LLM returned an empty response"
        raise LlmError(msg)
    return text


def strip_code_fence(text: str) -> str:
    """Remove trailing/leading markdown code fences from LLM output."""
    return _FENCE_RE.sub("", text.strip()).strip()


def parse_json(text: str) -> Any:
    """Parse JSON from LLM output, tolerating markdown fences."""
    return json.loads(strip_code_fence(text))


def chat_json(
    llm: LlmConfig,
    system: str,
    prompt: str,
    validate: Callable[[Any], Any] | None = None,
    images: list[Path] | None = None,
) -> Any:
    """Chat and parse JSON; validate, retrying up to MAX_RETRIES then failing loudly."""
    last_error = ""
    full_prompt = prompt
    for attempt in range(1, MAX_RETRIES + 1):
        log.debug("llm json: attempt %d/%d", attempt, MAX_RETRIES)
        text = chat(llm, system, full_prompt, images)
        try:
            data = parse_json(text)
            result = validate(data) if validate is not None else data
        except (json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
            last_error = str(exc)
            log.warning("llm json: attempt %d invalid (%s), retrying", attempt, last_error)
            full_prompt = (
                f"{prompt}\n\nPrevious answer was invalid: {last_error}. Reply again, JSON only."
            )
            continue
        return result
    msg = f"LLM produced invalid JSON after {MAX_RETRIES} attempts: {last_error}"
    log.error(msg)
    raise LlmError(msg)


def ping(llm: LlmConfig, timeout_s: float = 5.0) -> bool:
    """Non-fatal endpoint reachability check used by `init`."""
    try:
        client = build_client(llm)
        client.models.list(timeout=timeout_s)  # pyrefly: ignore[unresolved-attribute]
        return True
    except Exception as exc:  # pylint: disable=broad-except
        log.warning("llm endpoint %s unreachable: %s", llm.base_url, exc)
        return False
