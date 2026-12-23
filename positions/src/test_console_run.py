"""Tests for the run log's running / succeeded / failed indicator."""

import pytest
from streamlit.testing.v1 import AppTest

import console_app
from config import AccountConfig

TRACKER_OUTPUT = '''
print("[t] Processing: fidelity | CSV: input/acct.csv")
print("Found 1 ticker(s): UBER")
print("  Processing UBER...")
'''


@pytest.fixture
def panel(tmp_path, monkeypatch):
    csv = tmp_path / "acct.csv"
    csv.write_text("x", encoding="utf-8")
    monkeypatch.setattr(console_app, "TRACKER", tmp_path / "tracker.py")
    monkeypatch.setattr(console_app, "_accounts", lambda: [
        AccountConfig("fidelity", "sheet", str(csv))])
    monkeypatch.setattr(console_app, "_schwab_token_line", lambda: None)
    monkeypatch.setattr(console_app.history, "record", lambda *a, **k: None)

    def script():
        import console_app
        console_app.panel_run(console_app._accounts())

    return AppTest.from_function(script, default_timeout=30)


def run(panel, exit_code):
    console_app.TRACKER.write_text(
        TRACKER_OUTPUT + f"raise SystemExit({exit_code})", encoding="utf-8")
    at = panel.run()
    at.button(key="go_acct").click().run()
    assert not at.exception
    return at


def last_line(at):
    return at.code[0].value.splitlines()[-1]


def test_success(panel):
    at = run(panel, 0)
    assert "SUCCEEDED: acct" in at.success[0].value
    assert last_line(at).startswith("✅ SUCCEEDED: acct — 1 ticker(s)")
    at.run()        # still there after an unrelated rerun
    assert "SUCCEEDED" in at.success[0].value


def test_failure(panel):
    at = run(panel, 1)
    assert "FAILED: acct" in at.error[0].value
    assert "exited with code 1" in last_line(at)
    assert not at.success


def test_interrupted_run_is_not_shown_as_finished(panel):
    at = panel
    at.session_state["run_log"] = ["Found 1 ticker(s): UBER"]
    at.run()
    assert not at.exception
    assert any("INTERRUPTED" in w.value for w in at.warning)
    assert not at.success and not at.error


def test_running_until_the_tracker_exits(panel, monkeypatch):
    states = []
    real = console_app._show_run

    def spy(status_slot, log_slot, state, text, lines):
        states.append((state, text))
        real(status_slot, log_slot, state, text, lines)

    monkeypatch.setattr(console_app, "_show_run", spy)
    run(panel, 0)
    assert [s for s, _ in states[:-1]] == ["running"] * (len(states) - 1)
    assert states[-1][0] == "ok"
    assert any("UBER (1/1)" in t for _, t in states)
