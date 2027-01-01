"""Unit tests for app/progress.py: thread-keyed progress tracking that the
run registry surfaces as RunStatus.progress for the UI.
"""

# pylint: disable=redefined-outer-name, protected-access

from __future__ import annotations

import threading

from app import progress


class TestProgress:
    def test_report_stores_latest_for_named_thread(self):
        # server runs execute on threads named "run-<id>" (app/server.py)
        target = threading.Thread(target=progress.report, args=(2, 5, "e02 summary"), name="run-abc")
        target.start()
        target.join()
        state = progress.get("abc")
        assert state is not None
        assert (state.done, state.total, state.label) == (2, 5, "e02 summary")

    def test_latest_report_wins(self):
        for done in (0, 1, 2):
            thread = threading.Thread(target=progress.report, args=(done, 3, f"step {done}"), name="run-repeat")
            thread.start()
            thread.join()
        state = progress.get("repeat")
        assert state is not None
        assert (state.done, state.total) == (2, 3)

    def test_unnamed_thread_reports_without_tracking(self):
        # CLI runs fall back to logging only: no run id, nothing stored
        progress.report(1, 1, "solo")
        assert progress.get("") is None

    def test_begin_starts_at_zero(self):
        thread = threading.Thread(target=progress.begin, args=(7, "prompts"), name="run-begin")
        thread.start()
        thread.join()
        state = progress.get("begin")
        assert state is not None
        assert (state.done, state.total, state.label) == (0, 7, "prompts")

    def test_get_unknown_run_is_none(self):
        assert progress.get("nope") is None

    def test_set_detail_updates_stored_progress(self):
        def body():
            progress.begin(4, "video")
            progress.set_detail(0.42)

        thread = threading.Thread(target=body, name="run-detail")
        thread.start()
        thread.join()
        state = progress.get("detail")
        assert state is not None
        assert (state.done, state.total) == (0, 4)
        assert state.detail == 0.42

    def test_set_detail_records_the_step_it_belongs_to(self):
        def body():
            progress.begin(4, "video")
            progress.set_detail(0.1, "e03")

        thread = threading.Thread(target=body, name="run-step")
        thread.start()
        thread.join()
        state = progress.get("step")
        assert state is not None
        assert state.step == "e03"

    def test_set_detail_keeps_the_previous_step_when_unnamed(self):
        def body():
            progress.begin(4, "video")
            progress.set_detail(0.1, "e03")
            progress.set_detail(0.2)

        thread = threading.Thread(target=body, name="run-stepprev")
        thread.start()
        thread.join()
        state = progress.get("stepprev")
        assert state is not None
        assert state.step == "e03"
        assert state.detail == 0.2

    def test_set_detail_clamps_to_unit_interval(self):
        def body():
            progress.begin(2, "video")
            progress.set_detail(-0.5)
            progress.set_detail(1.5)

        thread = threading.Thread(target=body, name="run-clamp")
        thread.start()
        thread.join()
        state = progress.get("clamp")
        assert state is not None
        assert state.detail == 1.0

    def test_bar_prefix_is_fixed_and_note_appends(self, monkeypatch):
        # the live bar's prefix stays the begin() step name for the whole run;
        # per-step labels are appended at the END of the line (a task field)
        import io

        from rich.console import Console

        monkeypatch.setattr(progress, "console", Console(force_terminal=True, file=io.StringIO()))
        name = threading.current_thread().name
        try:
            progress.begin(2, "image analysis")
            progress.report(1, 2, "character reused")
            entry = progress._bars[name]
            task = entry.progress.tasks[entry.task]
            assert task.description == "image analysis"  # the prefix never changes
            assert task.fields["note"] == "character reused"
            assert task.completed == 1
        finally:
            progress._bars.pop(name, None)

    def test_set_detail_without_a_reported_step_is_noop(self):
        # no begin()/report() yet: nothing to attach the fraction to
        thread = threading.Thread(target=progress.set_detail, args=(0.5,), name="run-nostep")
        thread.start()
        thread.join()
        assert progress.get("nostep") is None

    def test_set_detail_off_a_run_thread_is_noop(self):
        # CLI-style thread: no run id, nothing stored, no crash
        progress.set_detail(0.25)


class TestAborts:
    def test_cancelled_run_raises_on_its_own_thread(self):
        # the run thread sees the token and unwinds; other threads do not
        progress.request_cancel("go")
        assert progress.cancelled("go")

        outcome: list[str] = []

        def body():
            try:
                progress.raise_if_cancelled()
            except progress.Aborted:
                outcome.append("aborted")

        thread = threading.Thread(target=body, name="run-go")
        thread.start()
        thread.join()
        assert outcome == ["aborted"]

        outcome.clear()
        other = threading.Thread(target=body, name="run-other")
        other.start()
        other.join()
        assert not outcome  # a different run is unaffected

    def test_cli_thread_never_aborts(self):
        # request_cancel targets a run id, but a bare main thread (CLI) has
        # no run: raise_if_cancelled is a no-op there
        progress.raise_if_cancelled()
