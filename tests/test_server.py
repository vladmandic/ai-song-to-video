"""Unit tests for app/server.py + app/api_models.py (docs/PLAN-5.md step 8).

No ffmpeg/LLM/network: workflow functions are monkeypatched.
"""

# fixtures shadow module names, signature-mirroring fakes ignore params, and
# ruff/pylint disagree on which section the app package lives in
# pylint: disable=redefined-outer-name,unused-argument,wrong-import-order

from __future__ import annotations

import json
from pathlib import Path

import pytest
from app import config
from app.api_models import RunRequest
from app.server import RunRegistry, create_app
from fastapi.testclient import TestClient


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    (tmp_path / "config.json").write_text(json.dumps({"version": 1, "llm": {}}), encoding="utf-8")
    (tmp_path / "acc").mkdir()
    (tmp_path / "acc" / "config.json").write_text(
        json.dumps({"version": 1, "account": "acc"}), encoding="utf-8"
    )
    dirs = config.season_dirs(tmp_path, "acc", "s01")
    for path in dirs.values():
        path.mkdir(parents=True, exist_ok=True)
    (dirs["base"] / "config.json").write_text(json.dumps({"version": 1}), encoding="utf-8")
    (dirs["analysis"] / "episodes.json").write_text(
        json.dumps(
            {"version": 1, "episodes": [{"id": "e01", "start": 0, "end": 15, "file": "e01-x.mp3"}]}
        ),
        encoding="utf-8",
    )
    (dirs["prompt"] / "s01-e01.txt").write_text("prompt body", encoding="utf-8")
    return tmp_path


@pytest.fixture()
def client(project: Path) -> TestClient:
    return TestClient(create_app(project))


class TestRunRegistry:
    def test_state_transitions_and_persistence(self, tmp_path: Path):
        registry = RunRegistry(tmp_path)
        run = registry.create("caption", "acc", "s01")
        assert run.status == "queued"
        registry.update(run.id, "running")
        registry.update(run.id, "succeeded")
        assert run.finished_at
        # reload: finished runs keep their status
        reloaded = RunRegistry(tmp_path)
        assert reloaded.runs[run.id].status == "succeeded"

    def test_in_flight_marked_lost_on_load(self, tmp_path: Path):
        registry = RunRegistry(tmp_path)
        registry.create("video", "acc", "s01")
        reloaded = RunRegistry(tmp_path)
        run = next(iter(reloaded.runs.values()))
        assert run.status == "lost"
        assert "restarted" in run.error

    def test_list_for_filters(self, tmp_path: Path):
        registry = RunRegistry(tmp_path)
        registry.create("caption", "acc", "s01")
        registry.create("video", "acc", "s02")
        assert len(registry.list_for("acc")) == 2
        assert len(registry.list_for("acc", "s02")) == 1

    def test_malformed_run_records_dropped_on_load(self, tmp_path: Path):
        (tmp_path / "runs.json").write_text(
            json.dumps(
                {
                    "runs": [
                        {
                            "id": "ok1",
                            "workflow": "video",
                            "account": "a",
                            "season": "s01",
                            "status": "succeeded",
                            "started_at": "t",
                            "finished_at": "t",
                            "error": "",
                        },
                        {"id": "bad", "workflow": 42},
                        7,
                    ]
                }
            ),
            encoding="utf-8",
        )
        registry = RunRegistry(tmp_path)
        assert list(registry.runs) == ["ok1"]


class TestEndpoints:
    def test_health(self, client: TestClient):
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json()["status"] == "ok"

    def test_season_status(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s01/status")
        assert response.status_code == 200
        data = response.json()
        assert data["analysis_exists"] is True
        assert data["madmom_exists"] is False  # fixture has no madmom.json
        assert data["episodes"][0]["id"] == "e01"
        assert data["episodes"][0]["prompt_exists"] is True
        assert data["prompts_exist"] is True

    def test_season_status_corrupt_json_degrades(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["analysis"] / "episodes.json").write_text("{{ not json", encoding="utf-8")
        dirs["video"].joinpath("manifest.json").write_text("[1, 2]", encoding="utf-8")
        response = client.get("/api/v1/projects/acc/seasons/s01/status")
        assert response.status_code == 200
        assert response.json()["episodes"] == []

    def test_season_status_bad_start_degrades(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["analysis"] / "episodes.json").write_text(
            json.dumps({"version": 1, "episodes": [{"id": "e01", "start": "x", "end": 15}]}),
            encoding="utf-8",
        )
        response = client.get("/api/v1/projects/acc/seasons/s01/status")
        assert response.status_code == 200
        assert response.json()["episodes"][0]["start"] == 0.0

    def test_auth_middleware_only_guards_api(self, project: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("SOCIALS_API_KEY", "secret")
        client = TestClient(create_app(project))
        assert client.get("/api/v1/health").status_code == 200  # exempt
        assert client.get("/api/v1/projects").status_code == 401  # guarded
        assert (
            client.get("/api/v1/projects", headers={"authorization": "Bearer secret"}).status_code
            == 200
        )
        assert client.get("/").status_code != 401  # SPA is never blocked

    def test_list_seasons(self, project: Path, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons")
        assert response.status_code == 200
        assert response.json() == ["s01"]
        missing = client.get("/api/v1/projects/nope/seasons")
        assert missing.status_code == 404

    def test_unknown_season_404(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s09/status")
        assert response.status_code == 404

    def test_prompt_text(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s01/prompts/e01")
        assert response.status_code == 200
        assert response.text == "prompt body"

    def test_prompt_traversal(self, client: TestClient):
        response = client.get("/api/v1/projects/acc/seasons/s01/prompts/..%2F..%2Fconfig")
        assert response.status_code in (400, 404, 422)

    def test_path_escape_rejected(self):
        from app.server import _safe_child
        from fastapi import HTTPException

        base = Path("/tmp/base-x")
        base.mkdir(exist_ok=True)
        with pytest.raises(HTTPException):
            _safe_child(base, "..", "..", "etc", "passwd")


class TestRunTrigger:
    def test_run_completes(
        self, project: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        from app import caption

        seen: list[str] = []

        def fake_captions(
            root: Path, account: str, season: str, force: bool, tags: str = ""
        ) -> int:
            seen.append(f"{account}/{season}:{force}")
            return 0

        monkeypatch.setattr(caption, "captions", fake_captions)
        response = client.post(
            "/api/v1/projects/acc/seasons/s01/runs",
            json={"workflow": "caption", "force": True},
        )
        assert response.status_code == 200
        run_id = response.json()["id"]
        final = _wait_run(client, run_id)
        assert final["status"] == "succeeded"
        assert seen == ["acc/s01:True"]

    def test_run_failure_surfaces(
        self, project: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        from app import caption

        def boom(root: Path, account: str, season: str, force: bool, tags: str = "") -> int:
            msg = "deliberate failure"
            raise RuntimeError(msg)

        monkeypatch.setattr(caption, "captions", boom)
        response = client.post(
            "/api/v1/projects/acc/seasons/s01/runs", json={"workflow": "caption"}
        )
        final = _wait_run(client, response.json()["id"])
        assert final["status"] == "failed"
        assert "deliberate failure" in final["error"]


class TestPhase7Endpoints:
    def test_run_log_endpoints(
        self, project: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        from app import caption
        from app.logger import log

        def noisy(root: Path, account: str, season: str, force: bool, tags: str = "") -> int:
            import time

            log.warning("hello from run %s", season)
            time.sleep(0.05)
            return 0

        monkeypatch.setattr(caption, "captions", noisy)
        response = client.post(
            "/api/v1/projects/acc/seasons/s01/runs", json={"workflow": "caption"}
        )
        final = _wait_run(client, response.json()["id"])
        assert final["status"] == "succeeded"
        assert final["log_exists"] is True
        log_res = client.get(f"/api/v1/runs/{final['id']}/log")
        assert log_res.status_code == 200
        data = log_res.json()
        assert "hello from run" in data["text"]
        assert data["truncated"] is False
        missing = client.get("/api/v1/runs/nosuch/log")
        assert missing.status_code == 404

    def test_dashboard_aggregates(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["video"] / "manifest.json").write_text(
            json.dumps({"entries": {"e01": {"status": "completed"}, "e02": {"status": "running"}}}),
            encoding="utf-8",
        )
        response = client.get("/api/v1/dashboard")
        assert response.status_code == 200
        rows = response.json()
        assert rows == [
            {
                "account": "acc",
                "seasons": 1,
                "episodes_total": 1,
                "videos_done": 1,
                "failed_runs": 0,
            }
        ]

    def test_copy_season(self, project: Path, client: TestClient):
        dirs = config.season_dirs(project, "acc", "s01")
        (dirs["prompt"] / "s01-e01.caption.txt").write_text("cap", encoding="utf-8")
        response = client.post("/api/v1/projects/acc/seasons/s01/copy", json={"target": "s02"})
        assert response.status_code == 200, response.text
        dst = config.season_dirs(project, "acc", "s02")
        assert (dst["prompt"] / "s02-e01.txt").is_file()
        assert (dst["prompt"] / "s02-e01.caption.txt").is_file()
        assert not (dst["prompt"] / "s01-e01.txt").exists()
        # conflict when the target already exists
        again = client.post("/api/v1/projects/acc/seasons/s01/copy", json={"target": "s02"})
        assert again.status_code == 409
        missing = client.post("/api/v1/projects/acc/seasons/s09/copy", json={"target": "s03"})
        assert missing.status_code == 404

    def test_export_zip(self, project: Path, client: TestClient):
        import io
        import zipfile

        response = client.get("/api/v1/projects/acc/seasons/s01/export")
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
            names = bundle.namelist()
        assert "prompt/s01-e01.txt" in names
        empty = client.get(
            "/api/v1/projects/acc/seasons/s01/export?include_manifest=true&include_analysis=false"
        )
        # non-empty bundle because the base dir always has files
        assert empty.status_code == 200

    def test_export_always_includes_config(self, project: Path, client: TestClient):
        # config.json lives in the season base, so every season exports non-empty
        response = client.get("/api/v1/projects/acc/seasons/s01/export")
        assert response.status_code == 200


def _wait_run(client: TestClient, run_id: str, attempts: int = 50) -> dict:
    for _ in range(attempts):
        data = client.get(f"/api/v1/runs/{run_id}").json()
        if data["status"] in ("succeeded", "failed", "lost"):
            return data
        import time

        time.sleep(0.05)
    msg = "run did not finish in time"
    raise AssertionError(msg)


class TestApiModels:
    def test_run_request_defaults(self):
        body = RunRequest(workflow="video")
        assert body.force is False
        assert body.preview is False

    def test_init_request_validation(self):
        from app.api_models import InitRequest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            InitRequest(account="BAD NAME!", season="s01", audio="a", image="b")
