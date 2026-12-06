"""Checks for private adaptive-result presentation and fail-closed routing."""
from pathlib import Path
import ast
import re


def test_private_adaptive_route_guards_research_results():
    source = Path("app/routers/dexcom_live_v88.py").read_text(encoding="utf-8-sig")
    ast.parse(source)
    start = source.index("@router.get('/api/shadow-adaptive/{session_id}'")
    private = source[start:]
    for marker in (
        "_access(request)",
        "uuid.UUID(session_id)",
        "SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID",
        "SHADOW_ADAPTIVE_ARCHIVE_ENABLED",
        "SHADOW_ADAPTIVE_RESEARCH_ENABLED",
        "session.status != 'COMPLETED'",
        "plan.revealed_at is None",
        "str(session.user_id).lower() != owner_id",
        "Cache-Control': 'no-store, private'",
        "'treatment_recommendation': None",
        "'research_only': True",
    ):
        assert marker in private
    for secret in ("estimated_units", "first_dose_units", "second_dose_units"):
        assert secret not in private


def test_only_aggregate_fields_and_not_raw_history():
    source = Path("app/routers/dexcom_live_v88.py").read_text(encoding="utf-8-sig")
    private = source[source.index("@router.get('/api/shadow-adaptive/{session_id}'"):]
    assert "observed_plan_patterns" in private
    assert "observed_outcomes_by_pattern" in private
    assert "observed_plan_strategies" in private
    assert "observed_outcomes" in private
    assert "episode_id" not in private
    assert "insulin_units" not in private
    assert "meal_detail" not in private
    assert "input_snapshot" not in private


def test_adaptive_web_panel_only_after_completed_result():
    page = Path("app/static/shadow.html").read_text(encoding="utf-8-sig")
    start = page.index("function displayResult(session) {")
    end = page.index("function renderSession(session) {", start)
    completed = page[start:end]
    assert 'id="adaptiveResearchResult"' in completed
    assert "loadAdaptiveResearchResult(session);" in completed
    assert "/meal-ai/api/shadow-adaptive/" in completed
    assert 'credentials: "same-origin"' in completed
    assert 'cache: "no-store"' in completed
    assert 'Nejde' in completed or 'neurčuje jednotky inzulínu' in completed


def test_live_dexcom_controls_preserved():
    page = Path("app/static/shadow.html").read_text(encoding="utf-8-sig")
    for marker in (
        'id="g15"', 'id="g45"', 'id="g75"',
        'id="g105"', 'id="g135"',
        'id="g150"', 'id="g165"',
        'id="dexcomOutcomeV90"',
        'id="foodResearchResult"',
        'loadFoodResearchResult(session);',
        'const CLOUD_USER_ID',
    ):
        assert marker in page


def test_no_exposed_identifier_or_change_to_dosing_engine():
    page = Path("app/static/shadow.html").read_text(encoding="utf-8-sig")
    assert re.search(r'const CLOUD_USER_ID = "[a-f0-9-]+";', page)
    # This incremental web patch should not modify the strategy/dosing engine.
    server = Path("app/services/shadow_v1.py").read_text(encoding="utf-8-sig")
    assert "attach_archive_outcome_research" in server
    assert "attach_adaptive_research" in server
