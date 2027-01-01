"""Shared OpenAI-compatible chat helper (docs/PLAN-2.md: extracted app/llm.py).

Used by analyze (insights + timecodes) and analyze_image (vision). JSON calls
retry up to MAX_RETRIES times on invalid JSON/schema failures, then raise
LlmError. When a capture directory is given, every request payload written to
the LLM is also saved as JSON next to the workflow outputs (base64 images
stubbed).
"""

from __future__ import annotations

import base64
import itertools
import json
import mimetypes
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from openai import OpenAI

from app import progress, timing
from app.config import LlmConfig
from app.logger import log

MAX_RETRIES = 9
# INFO-level LLM JSON dumps are truncated to this many characters (the full
# dump goes to DEBUG and to the capture files); answers routinely run 2k+
# characters and a whole guideline in one log line is unreadable
_INFO_DUMP_LIMIT = 400
# NOT re.MULTILINE: only a fence wrapping the whole output is stripped; an
# anchored-per-line pattern would also eat fence-looking lines inside strings
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$")
_LLM_SEQ = itertools.count(1)


class LlmError(Exception):
    """Raised when the LLM call fails or returns unusable output."""


class LlmTransportError(LlmError):
    """The endpoint itself failed (connection, auth, empty reply, no choices).

    A separate type because chat_json must tell "the answer was wrong" (feed
    the model its mistake back and retry) apart from "the endpoint did not
    answer" (retry the same prompt, and report the outage at the end).
    """


def image_data_uri(path: Path) -> str:
    """Encode a local image file as a base64 data URI for chat input."""
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


# hosts that count as "the LLM runs on this machine" for the local-render
# contention check (docs/PLAN-10.md): any of these in the endpoint URL means
# the LLM server shares the render GPU's memory budget.
LOCAL_LLM_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "local"})


def is_local_endpoint(base_url: str) -> bool:
    """True when the LLM endpoint host resolves to this machine.

    Used to detect LLM + local-tela render contention: both living on one
    box means the video step can unload the LLM weights first.
    """
    try:
        host = urlsplit(base_url).hostname
    except ValueError:
        return False
    return bool(host) and host in LOCAL_LLM_HOSTS


def server_root(base_url: str) -> str:
    """base_url minus a trailing /vN-style version segment (build_client's
    mirror: /unload lives on the server root, not under the version path)."""
    root = base_url.rstrip("/")
    head, _, last = root.rpartition("/")
    if head and re.fullmatch(r"v\d+.*", last):  # /v1, /v1beta, /v2 — same rule as build_client
        return head
    return root


UNLOAD_WAIT_SECONDS = 120  # how long /unload?wait=N may wait for a running request


def unload(llm: LlmConfig) -> bool:
    """Best-effort POST /unload to the LLM server so it releases its weights.

    Servers expose /unload on the root (not under /v1); it forwards QUIT to
    the engine, freeing VRAM/pinned RAM while the HTTP listener stays up.
    Contract (Strata docs/DETAILS.md, "Sharing the GPU with other programs"):
    the request needs Content-Type: application/json, and /unload answers 409
    while a request is running - with ``?wait=N`` it waits up to N seconds
    for the in-flight turn instead. Unloading is also transient by design:
    the next prompt reloads the weights (seconds while the model files sit
    in the OS file cache), so callers must unload right before the render,
    not once and done.
    Never raises: a failed unload only means the render will contend for
    memory, so callers log and continue either way.
    """
    url = f"{server_root(llm.base_url)}/unload?wait={UNLOAD_WAIT_SECONDS}"
    request = Request(url, method="POST")
    # servers gate /unload on a JSON content type even for an empty body
    # (Strata's BaseHTTP-based server answers 415 Unsupported Media Type without it)
    request.add_header("Content-Type", "application/json")
    if llm.api_key:
        request.add_header("Authorization", f"Bearer {llm.api_key}")
    try:
        with urlopen(request, timeout=UNLOAD_WAIT_SECONDS + 30) as response:
            status = getattr(response, "status", "?")
            log.info("llm weights released by %s (HTTP %s)", url, status)
            return True
    except OSError as exc:  # URLError and HTTPError are both OSError subclasses
        log.warning("llm unload request to %s failed (%s); the render will contend for memory", url, exc)
        return False


def unload_if_local(llm: LlmConfig, step: str = "") -> bool:
    """Release a LOCAL LLM's weights before a GPU-heavy workflow step.

    Every step that lives on this machine's GPU (a local tela render, asr's
    demucs/qwen, dlss' pipeline) contends with the LLM server for the same
    memory, so the weights go back before it starts. A remote endpoint has
    nothing to release here and is left alone. Returns True when an unload was
    attempted, False for a remote endpoint; a failed unload never raises.
    """
    if not is_local_endpoint(llm.base_url):
        return False
    log.info("gpu contention: releasing the local llm before %s", step or "the next gpu step")
    return unload(llm)


def build_client(llm: LlmConfig) -> OpenAI:
    """Build the OpenAI client; append /v1 when the base URL lacks a version path.

    Keeps `http://localhost:8080` and `http://localhost:8080/v1` interchangeable.
    """
    base = llm.base_url.rstrip("/")
    parsed = urlsplit(base)
    last = parsed.path.rsplit("/", 1)[-1]
    if not re.fullmatch(r"v\d+.*", last):  # /v1, /v1beta, /v2 — any versioned tail
        base = f"{base}/v1"
    return OpenAI(base_url=base, api_key=llm.api_key)


# the local model catalog is queried once per base URL, on the first chat call
_MODELS_LOGGED: set[str] = set()


def log_local_models(llm: LlmConfig) -> None:
    """Log the model catalog of a local LLM endpoint once per base URL.

    Queries <base>/v1/models (the same base `build_client` would use) so every
    run log records what server is actually listening: the model count, the
    model ids, and whether the configured `llm.model` is among them.
    Best effort: a failed query logs a warning and never breaks the chat call.
    """
    if not is_local_endpoint(llm.base_url) or llm.base_url in _MODELS_LOGGED:
        return
    _MODELS_LOGGED.add(llm.base_url)
    try:
        models = list(build_client(llm).with_options(timeout=15.0, max_retries=0).models.list())
    except Exception as exc:  # pylint: disable=broad-exception-caught  # any endpoint/auth failure just skips the line
        log.warning("local llm models query against %s failed (%s)", llm.base_url, exc)
        return
    ids = [model.id for model in models]
    configured = "yes" if llm.model in ids else "NOT LISTED"
    log.info(
        "local llm %s: %d model(s) [%s]: %s",
        server_root(llm.base_url),
        len(ids),
        f"configured model {llm.model}: {configured}",
        ", ".join(ids) or "(none)",
    )


def chat(
    llm: LlmConfig,
    system: str,
    prompt: str,
    images: list[Path] | None = None,
    capture: Path | None = None,
) -> str:
    """Single chat completion; images (if given) become vision content parts.

    `capture` is a directory for the request-payload JSON audit trail; base64
    image payloads are stubbed with a byte count instead of being stored.
    """
    # a cancelled run submits no new requests; an in-flight one still finishes
    progress.raise_if_cancelled()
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
    log_local_models(llm)
    if capture is not None:
        write_request_capture(capture, llm, messages)
    started = time.monotonic()
    try:
        response = client.chat.completions.create(
            model=llm.model,
            messages=cast(Any, messages),  # openai TypedDict params vs dynamic dicts
        )
    except Exception as exc:  # openai API/connection errors -> retryable LlmError
        timing.mark("llm", time.monotonic() - started)
        # openai error strings can embed the request body (base64 image
        # payloads); log only the type and a message head.
        msg = f"LLM request failed: {type(exc).__name__}: {str(exc)[:200]}"
        raise LlmTransportError(msg) from exc
    timing.mark("llm", time.monotonic() - started)
    if not response.choices:
        msg = "LLM returned no choices"
        raise LlmTransportError(msg)
    text = response.choices[0].message.content
    if capture is not None:
        write_response_capture(capture, llm, text)
    if not text:
        msg = "LLM returned an empty response"
        raise LlmTransportError(msg)
    return text


def stub_data_uri(uri: str) -> str:
    """'data:image/png;base64,...' -> 'data:image/png;base64,<N bytes - b64 omitted>'."""
    if not uri.startswith("data:"):
        return uri
    head, _, data = uri.partition(",")
    return f"{head},<{len(base64.b64decode(data))} bytes - b64 omitted>"


def write_request_capture(directory: Path, llm: LlmConfig, messages: list[dict[str, Any]]) -> Path | None:
    """Save one request payload as JSON; returns the path (best effort, never raises)."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        # pid keeps captures from concurrent processes (CLI + server) apart
        path = directory / f"llm-request-{stamp}-{os.getpid()}-{next(_LLM_SEQ):03d}.json"
        payload: dict[str, Any] = {
            "model": llm.model,
            "base_url": llm.base_url,
            "messages": [
                {
                    "role": message["role"],
                    "content": [_stub_part(cast(Any, part)) for part in _as_parts(message["content"])],
                }
                for message in messages
            ],
        }
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        log.debug('llm capture: request="%s"', path.name)
        return path
    except (OSError, KeyError, TypeError) as exc:
        log.warning("llm capture failed (%s); continuing without it", exc)
    return None


def write_response_capture(directory: Path, llm: LlmConfig, text: str | None) -> Path | None:
    """Save the raw response text as JSON before any fence/JSON parsing."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())
        path = directory / f"llm-response-{stamp}-{os.getpid()}-{next(_LLM_SEQ):03d}.json"
        payload: dict[str, Any] = {"model": llm.model, "raw_text": text}
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        log.debug('llm capture: response="%s"', path.name)
        return path
    except (OSError, TypeError) as exc:
        log.warning("llm capture failed (%s); continuing without it", exc)
    return None


def _as_parts(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return cast(list[dict[str, Any]], content)


def _stub_part(part: dict[str, Any]) -> dict[str, Any]:
    if part["type"] == "image_url" and "image_url" in part:
        return {"type": "image_url", "image_url": {"url": stub_data_uri(part["image_url"]["url"])}}
    return dict(part)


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
    capture: Path | None = None,
) -> Any:
    """Chat and parse JSON; validate, retrying up to MAX_RETRIES then failing loudly."""
    last_error = ""
    transport_failures = 0
    full_prompt = prompt
    for attempt in range(1, MAX_RETRIES + 1):
        log.debug("llm json: attempt %d/%d", attempt, MAX_RETRIES)
        try:
            text = chat(llm, system, full_prompt, images, capture=capture)
            data = parse_json(text)
            if isinstance(data, dict):  # show what was analyzed and to what end
                dump = json.dumps(data)
                log.debug("llm json: %s", dump)
                head = dump if len(dump) <= _INFO_DUMP_LIMIT else f"{dump[:_INFO_DUMP_LIMIT]} ... ({len(dump)} chars)"
                log.info("llm json: %s", head)
            result = validate(data) if validate is not None else data
        except (
            LlmError,
            json.JSONDecodeError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
        ) as exc:
            # chat() raises Aborted on a cancelled run: it is not in the tuple
            # above, so it unwinds straight out instead of burning another retry
            last_error = str(exc)
            # endpoint-side failures vs a wrong answer: only the latter is fed
            # back to the model as "your previous answer was invalid"
            transport = isinstance(exc, LlmTransportError)
            transport_failures = transport_failures + 1 if transport else 0
            log.warning(
                "llm json: attempt %d %s (%s), retrying",
                attempt,
                "transport error" if transport else "invalid answer",
                last_error,
            )
            if not transport:
                full_prompt = f"{prompt}\n\nPrevious answer was invalid: {last_error}. Reply again, JSON only."
            continue
        return result
    kind = "reached the LLM endpoint" if transport_failures else "produced valid JSON"
    msg = f"LLM {kind} after {MAX_RETRIES} attempts: {last_error}"
    log.error(msg)
    raise LlmError(msg)


def ping(llm: LlmConfig, timeout_s: float = 5.0) -> bool:
    """Non-fatal endpoint reachability check used by `init`."""
    try:
        client = build_client(llm)
        client.models.list(timeout=timeout_s)  # pyrefly: ignore[unresolved-attribute]
        return True
    except Exception:  # pylint: disable=broad-except
        # log.warning("llm endpoint %s unreachable: %s", llm.base_url, exc)
        return False
