"""Access-control tests. Fake DB, synthetic token and user IDs; never contact Render."""
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.database import get_db
from app.routers import decision_sessions as routes
from app.routers import meal_ai_v8 as beta
from app.services import shadow_access as auth

TOKEN = 'synthetic-beta-token-not-for-production-123456'
OWNER, OTHER, SESSION = uuid4(), uuid4(), uuid4()


class FakeDB:
    def __init__(self):
        self.queries = 0
        self.actual_owner = OWNER

    def scalar(self, query):
        self.queries += 1
        return self.actual_owner


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setenv('RENDER', 'true')
    monkeypatch.setenv('MEAL_AI_BETA', '1')
    monkeypatch.setenv('MEAL_AI_BETA_TOKEN', TOKEN)
    monkeypatch.setenv('SHADOW_BETA_OWNER_USER_ID', str(OWNER))
    app = FastAPI()
    app.include_router(routes.router)
    db = FakeDB()
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(routes, 'get_active_decision_session_ids', lambda **kw: [])
    monkeypatch.setattr(routes, 'get_active_decision_session_id', lambda **kw: None)
    with TestClient(app, base_url='https://testserver') as client:
        yield client, db


def login(client):
    return client.post('/decision-sessions/auth/session?remember=true', headers={'Authorization': 'Bearer ' + TOKEN})


def active(client, owner=OWNER, **kwargs):
    return client.get(f'/decision-sessions/active/{owner}/all', **kwargs)


def test_anonymous_cannot_read_or_modify_any_session(cloud):
    c, db = cloud
    data = {'user_id': str(OWNER), 'decision_at': datetime.now(timezone.utc).isoformat(), 'glucose': {'current': 7}}
    plan = {'strategy': 'NONE', 'total_novorapid_units': 0}
    paths = [('GET', f'/active/{OWNER}/all', None), ('GET', f'/active/{OWNER}', None),
             ('GET', f'/{SESSION}', None), ('POST', '', data),
             ('POST', f'/{SESSION}/user-plan', plan), ('PUT', f'/{SESSION}/user-plan?user_id={OWNER}', plan),
             ('POST', f'/{SESSION}/replace', data), ('POST', f'/{SESSION}/cancel', None),
             ('POST', f'/{SESSION}/outcome', {'baseline_glucose': 7, 'glucose_15m': 7})]
    for method, path, body in paths:
        r = c.request(method, '/decision-sessions' + path, **({'json': body} if body is not None else {}))
        assert r.status_code == 401, (method, path, r.status_code, r.text)
    assert db.queries == 0


def test_cookie_login_and_owner_only(cloud):
    c, db = cloud
    r = login(c)
    assert r.status_code == 200
    cookie = r.headers['set-cookie'].lower()
    for attr in ('shadow_beta_session=', 'httponly', 'secure', 'samesite=strict', 'path=/decision-sessions', 'max-age='):
        assert attr in cookie
    assert TOKEN not in r.headers['set-cookie'] and TOKEN not in r.text
    assert active(c).status_code == 200
    assert active(c).headers['cache-control'] == 'no-store'
    assert active(c, OTHER).status_code == 404
    db.actual_owner = OTHER
    assert c.get(f'/decision-sessions/{SESSION}').status_code == 404
    assert c.post(f'/decision-sessions/{SESSION}/cancel').status_code == 404
    assert c.put(f'/decision-sessions/{SESSION}/user-plan?user_id={OWNER}', json={'strategy': 'NONE', 'total_novorapid_units': 0}).status_code == 404
    assert c.post(f'/decision-sessions/{SESSION}/replace', json={'user_id': str(OWNER), 'decision_at': datetime.now(timezone.utc).isoformat(), 'glucose': {'current': 7}}).status_code == 404


def test_bearer_login_rejects_wrong_token_and_cross_origin(cloud):
    c, _ = cloud
    assert c.post('/decision-sessions/auth/session', headers={'Authorization': 'Bearer wrong'}).status_code == 401
    assert c.post('/decision-sessions/auth/session', headers={'Authorization': 'Bearer ' + TOKEN, 'Origin': 'https://other.invalid'}).status_code == 403
    assert active(c, headers={'Authorization': 'Bearer ' + TOKEN}).status_code == 200
    assert active(c, headers={'Authorization': 'Bearer ' + TOKEN, 'Origin': 'https://other.invalid'}).status_code == 403


def test_cookie_cannot_be_reused_from_meal_ai(cloud):
    c, _ = cloud
    c.cookies.set(auth.COOKIE, beta._session_cookie_value(TOKEN), path='/decision-sessions')
    assert active(c).status_code == 401


def test_logout_and_token_rotation(cloud, monkeypatch):
    c, _ = cloud
    assert login(c).status_code == 200
    assert active(c).status_code == 200
    assert c.post('/decision-sessions/auth/logout').status_code == 200
    assert active(c).status_code == 401
    assert login(c).status_code == 200
    monkeypatch.setenv('MEAL_AI_BETA_TOKEN', TOKEN + '-rotated')
    assert active(c).status_code == 401


def test_missing_owner_and_disabled_beta_fail_closed(cloud, monkeypatch):
    c, _ = cloud
    monkeypatch.delenv('SHADOW_BETA_OWNER_USER_ID')
    assert login(c).status_code == 503
    monkeypatch.setenv('SHADOW_BETA_OWNER_USER_ID', str(OWNER))
    monkeypatch.setenv('MEAL_AI_BETA', '0')
    assert login(c).status_code == 403


def test_local_research_is_not_available_on_arbitrary_host(cloud, monkeypatch):
    c, _ = cloud
    monkeypatch.setenv('RENDER', '0')
    assert active(c).status_code == 200  # testserver + testclient only
    with TestClient(c.app, base_url='https://remote.invalid') as remote:
        assert active(remote).status_code == 403
