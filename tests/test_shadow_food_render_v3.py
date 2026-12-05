from pathlib import Path
import re


def test_new_research_panel_in_completed_result():
    page = Path("app/static/shadow.html").read_text(encoding="utf-8-sig")
    result_start = page.index("function displayResult(session) {")
    result_end = page.index("\nfunction renderSession(session) {", result_start)
    result = page[result_start:result_end]
    assert 'id="foodResearchResult"' in result
    assert "loadFoodResearchResult(session);" in result
    assert '/meal-ai/api/shadow-food/' in result
    assert 'credentials: "same-origin"' in result
    assert 'cache: "no-store"' in result
    assert "Nejde o doporučení splitu" in result


def test_current_dexcom_controls_preserved():
    page = Path("app/static/shadow.html").read_text(encoding="utf-8-sig")
    for field in (
        'id="glucose45"', 'id="g15"', 'id="g45"',
        'id="g75"', 'id="g105"', 'id="g135"',
        'id="g150"', 'id="g165"'
    ):
        assert field in page
    assert 'Array.from({length: 12}, (_, i) => (i + 1) * 15)' in page
    assert 'DEXCOM_OUTCOME_V90_HORIZONS.map' in page
    assert 'id="dexcomLiveV89M45"' in page


def test_cloud_user_id_not_same_as_local_user_id():
    page = Path("app/static/shadow.html").read_text(encoding="utf-8-sig")
    local = re.search(r'const LOCAL_USER_ID = "([a-f0-9-]+)";', page)
    cloud = re.search(r'const CLOUD_USER_ID = "([a-f0-9-]+)";', page)
    assert local and cloud
    assert cloud.group(1) != local.group(1)
    assert 'return isCloud() ? CLOUD_USER_ID : LOCAL_USER_ID;' in page


def test_private_router_guards_results_and_never_issues_dose():
    router = Path("app/routers/dexcom_live_v88.py").read_text(encoding="utf-8-sig")
    marker = router.index("@router.get('/api/shadow-food/{session_id}'")
    section = router[marker:]
    assert "_access(request)" in section
    assert "session.status != 'COMPLETED'" in section
    assert "plan.revealed_at is None" in section
    assert "'treatment_recommendation': None" in section
    assert "'Cache-Control': 'no-store, private'" in section
    assert "estimated_units" not in section
    assert "first_dose_units" not in section


def test_server_model_only_adds_evidence():
    server = Path("app/services/shadow_v1.py").read_text(encoding="utf-8-sig")
    assert "result = attach_food_pattern_research(" in server
    assert "evidence_snapshot" in server
