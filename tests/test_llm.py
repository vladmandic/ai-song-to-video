"""Unit tests for app/llm.py payload capture helpers."""

from __future__ import annotations

import base64
import json

from app.config import LlmConfig
from app.llm import build_client, write_request_capture, write_response_capture


def _llm() -> LlmConfig:
    return LlmConfig(model="test-model", base_url="http://localhost:8080")


def test_capture_writes_stubbed_payload(tmp_path):
    payload = base64.b64encode(b"z" * 999).decode("ascii")
    messages = [
        {"role": "system", "content": "SYSTEM PROMPT"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "hello"},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{payload}"}},
            ],
        },
    ]
    path = write_request_capture(tmp_path, _llm(), messages)
    assert path is not None
    written = json.loads(path.read_text())
    assert written["model"] == "test-model"
    assert written["messages"][0]["content"][0]["text"] == "SYSTEM PROMPT"
    image_part = written["messages"][1]["content"][1]
    assert "999 bytes" in image_part["image_url"]["url"]
    assert payload not in path.read_text()


def test_capture_never_raises_on_bad_dir(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory")  # mkdir inside fails
    messages = [{"role": "system", "content": "x"}]
    # content is a plain str here, not a list -> guarded by the OSError/best-effort path
    path = write_request_capture(blocker, _llm(), messages)
    assert path is None


def test_response_capture_saves_raw_text(tmp_path):
    raw = '```json\n{"episodes": []}\n```'  # fenced: capture is PRE-parse
    path = write_response_capture(tmp_path, _llm(), raw)
    assert path is not None
    assert path.name.startswith("llm-response-")
    written = json.loads(path.read_text())
    assert written["raw_text"] == raw  # untouched, fences intact
    assert written["model"] == "test-model"


def test_response_capture_handles_none_text(tmp_path):
    path = write_response_capture(tmp_path, _llm(), None)
    assert path is not None
    assert json.loads(path.read_text())["raw_text"] is None


def test_build_client_appends_v1_only_when_unversioned():
    plain = build_client(LlmConfig(base_url="http://host:8080"))
    assert plain.base_url.path == "/v1/"
    explicit = build_client(LlmConfig(base_url="http://host:8080/v1"))
    assert explicit.base_url.path == "/v1/"
    beta = build_client(LlmConfig(base_url="http://host:8080/v1beta"))
    assert beta.base_url.path == "/v1beta/"  # versioned tails are never doubled
