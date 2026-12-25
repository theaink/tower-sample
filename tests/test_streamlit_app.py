"""Smoke test for Streamlit UI (app.py) verifying disclaimer rendering and explicit Calculate button trigger."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

from core.constants import load_design_constants


APP_PATH = Path(__file__).resolve().parent.parent / "app.py"


def test_streamlit_app_renders_cleanly_and_calculates_only_on_button_click() -> None:
    consts = load_design_constants()
    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()

    assert not at.exception, f"Initial Streamlit load raised exception: {at.exception}"
    # Both top and bottom mandatory disclaimers must render as warning banners
    disclaimer_warnings = [w.value for w in at.warning if consts.disclaimer_text in w.value]
    assert len(disclaimer_warnings) >= 2
    # Before clicking Calculate button, no auto calculation snapshot should exist
    assert "auto_calc_snapshot" not in at.session_state

    # Click top Calculate button in sidebar and verify optimization executes & renders cleanly
    at.sidebar.button(key="btn_run_auto_calc_top").click().run()
    assert not at.exception, f"Streamlit calculate run raised exception: {at.exception}"
    assert "auto_calc_snapshot" in at.session_state
    assert at.session_state["auto_calc_snapshot"]["opt_result"].passed_count > 0
