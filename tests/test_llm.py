"""Unit tests for app/llm.py payload capture helpers."""

from __future__ import annotations

import base64
import json

from app import llm as llm_tools
from app.config import LlmConfig
from app.llm import build_client, is_local_endpoint, server_root, write_request_capture, write_response_capture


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


def test_is_local_endpoint():
    for url in (
        "http://localhost:8080",
        "http://localhost:8080/v1",
        "http://127.0.0.1:8080",
        "http://LOCAL:8080",  # hostname is case-normalized
        "http://local:8080",
        "http://[::1]:8080",
    ):
        assert is_local_endpoint(url), url
    for url in ("https://api.openai.com/v1", "http://gpu.tailnet:8080", "not a url", ""):
        assert not is_local_endpoint(url), url


def test_server_root_strips_version_segment():
    assert server_root("http://localhost:8080") == "http://localhost:8080"
    assert server_root("http://localhost:8080/v1") == "http://localhost:8080"
    assert server_root("http://localhost:8080/v1beta/") == "http://localhost:8080"
    assert server_root("http://localhost:8080/v1/chat") == "http://localhost:8080/v1/chat"


def test_unload_posts_to_root_with_bearer(monkeypatch):
    calls: list = []

    class _Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, **kwargs):
        calls.append((request, kwargs))
        return _Response()

    monkeypatch.setattr(llm_tools, "urlopen", fake_urlopen)
    ok = llm_tools.unload(LlmConfig(base_url="http://localhost:8080/v1"))
    assert ok
    request, kwargs = calls[0]
    # /unload lives on the root and, per Strata's docs, takes ?wait=N so a
    # running request yields 409-free once its turn finishes
    assert request.full_url.startswith("http://localhost:8080/unload")
    assert f"wait={llm_tools.UNLOAD_WAIT_SECONDS}" in request.full_url
    assert request.get_method() == "POST"
    assert request.get_header("Content-type") == "application/json"
    assert request.get_header("Authorization") == "Bearer test"  # DEFAULT_LLM_API_KEY
    assert kwargs["timeout"] > llm_tools.UNLOAD_WAIT_SECONDS


def test_unload_never_raises(monkeypatch):
    def boom(request, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(llm_tools, "urlopen", boom)
    assert llm_tools.unload(LlmConfig(base_url="http://localhost:8080")) is False


def test_unload_if_local_releases_a_local_endpoint(monkeypatch):
    seen: list[LlmConfig] = []
    monkeypatch.setattr(
        llm_tools,
        "unload",
        lambda llm: seen.append(llm) or True,  # pylint: disable=expression-not-assigned
    )
    llm = LlmConfig(base_url="http://127.0.0.1:8080/v1")
    assert llm_tools.unload_if_local(llm, "the asr step") is True
    assert seen == [llm]


def test_unload_if_local_skips_a_remote_endpoint(monkeypatch):
    def boom(_llm):
        raise AssertionError("a remote endpoint must not be unloaded")

    monkeypatch.setattr(llm_tools, "unload", boom)
    remote = LlmConfig(base_url="https://api.example.com/v1")
    assert llm_tools.unload_if_local(remote) is False


def test_build_client_appends_v1_only_when_unversioned():
    plain = build_client(LlmConfig(base_url="http://host:8080"))
    assert plain.base_url.path == "/v1/"
    explicit = build_client(LlmConfig(base_url="http://host:8080/v1"))
    assert explicit.base_url.path == "/v1/"
    beta = build_client(LlmConfig(base_url="http://host:8080/v1beta"))
    assert beta.base_url.path == "/v1beta/"  # versioned tails are never doubled
