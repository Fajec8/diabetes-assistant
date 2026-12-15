"""Synthetic, read-only tests. SQLite only; do not connect to the configured project DB."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base, get_db
from app.models.user import User
from app.models.meal import Meal
from app.models.insulin import InsulinDose
from app.models.decision_session import DecisionSession
from app.models.action_plan import ActionPlan
from app.services.shadow_recent_doses import merge_recorded_doses, recent_dose_context
from app.routers import decision_sessions as routes

T = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
TOKEN = 'synthetic-beta-recent-dose-tests-not-production-12345'


def dose(units, at):
    return {'units': units, 'administered_at': at.isoformat()}


def test_window_boundaries_and_exact_deduplication():
    a = T - timedelta(hours=3)
    b = T - timedelta(minutes=45)
    got = merge_recorded_doses([(2, a), (3, b), (4, a-timedelta(seconds=1)), (5, T+timedelta(seconds=1))],
                               {'recent_novorapid': [dose(3, b), dose(1, T)]}, T)
    assert [r['units'] for r in got] == [2, 3, 1]
    assert got[1]['sources'] == ['INSULIN_LOG', 'PREVIOUS_CONTEXT']
    assert not any(r['conflict'] for r in got)


def test_invalid_and_ambiguous_records_not_silently_adopted():
    a = T-timedelta(minutes=2)
    got = merge_recorded_doses([(2, a), (2, a+timedelta(seconds=5))],
        {'recent_novorapid': [dose(3,a), dose(True,a), dose(float('nan'),a), {'units': 9,'administered_at':'bad'},
                             {'units': 8,'administered_at':'2026-01-01T11:58:00'}, dose(-2,a)]}, T)
    assert len(got) == 3
    assert all(r['conflict'] for r in got)


@pytest.fixture
def history_db():
    # New in-memory database, never app.database.engine.
    engine = create_engine('sqlite+pysqlite:///:memory:')
    Base.metadata.create_all(engine, tables=[User.__table__, Meal.__table__, InsulinDose.__table__,
                                            DecisionSession.__table__, ActionPlan.__table__])
    owner, other = uuid4(), uuid4()
    with Session(engine) as db:
        db.add_all([User(id=owner,email='one@example.invalid',password_hash='synthetic'),
                    User(id=other,email='two@example.invalid',password_hash='synthetic')])
        db.flush()
        for uid, kind, units, at in [(owner,'NOVORAPID',2,T-timedelta(minutes=50)),
            (owner,'TRESIBA',20,T-timedelta(minutes=40)),(other,'NOVORAPID',99,T-timedelta(minutes=30)),
            (owner,'NOVORAPID',88,T-timedelta(hours=4)),(owner,'NOVORAPID',77,T+timedelta(minutes=1))]:
            db.add(InsulinDose(user_id=uid,insulin_type=kind,units=units,administered_at=at,source='TEST'))
        def situation(uid, at, status, snapshot):
            obj = DecisionSession(user_id=uid,decision_at=at,status=status,input_snapshot=snapshot)
            db.add(obj); db.flush(); return obj.id
        prior = situation(owner,T-timedelta(minutes=20),'WAITING_OUTCOME', {'recent_novorapid': [dose(2,T-timedelta(minutes=50)),dose(1,T-timedelta(minutes=60))]})
        older = situation(owner,T-timedelta(minutes=70),'WAITING_OUTCOME', {'recent_novorapid':[dose(66,T-timedelta(minutes=90))]})
        cancelled = situation(owner,T-timedelta(minutes=10),'CANCELLED',{'recent_novorapid':[dose(55,T-timedelta(minutes=15))]})
        foreign = situation(other,T-timedelta(minutes=5),'WAITING_OUTCOME',{'recent_novorapid':[dose(44,T-timedelta(minutes=15))]})
        future = situation(owner,T+timedelta(minutes=2),'WAITING_OUTCOME',{})
        for sid, source, first, second in [(prior,'USER',3,2),(prior,'SYSTEM_SHADOW',50,40),(older,'USER',4,None),
                                           (cancelled,'USER',55,None),(foreign,'USER',44,None),(future,'USER',33,None)]:
            db.add(ActionPlan(session_id=sid,source=source,status='PLAN',strategy='SPLIT' if second else 'SINGLE',
                              total_novorapid_units=first+(second or 0),first_dose_units=first,second_dose_units=second,
                              second_dose_delay_minutes=30 if second else None))
        db.commit()
        yield db, owner
    engine.dispose()


def test_history_reads_only_owner_latest_snapshot_and_real_doses(history_db):
    db, owner = history_db
    got = recent_dose_context(db,owner,T)
    assert [d['units'] for d in got['recorded_doses']] == [1,2]
    assert got['recorded_doses'][1]['sources'] == ['INSULIN_LOG','PREVIOUS_CONTEXT']
    assert got['window_hours'] == 3
    assert not db.new and not db.dirty and not db.deleted


def test_plans_separate_from_administered_records_split_parts_no_invented_times(history_db):
    db, owner = history_db
    got = recent_dose_context(db,owner,T)
    assert [p['parts'] for p in got['user_plan_references']] == [
        [{'part':1,'units':3.0},{'part':2,'units':2.0}], [{'part':1,'units':4.0}]]
    assert all('administered_at' not in part for p in got['user_plan_references'] for part in p['parts'])
    assert all(d['units'] not in (3,4,50,40,55,44,33,66,77,88,99,20) for d in got['recorded_doses'])


def test_rejects_timezone_naive_and_future(history_db):
    db, owner = history_db
    with pytest.raises(ValueError): recent_dose_context(db,owner,T.replace(tzinfo=None))
    with pytest.raises(ValueError): recent_dose_context(db,owner,datetime.now(timezone.utc)+timedelta(days=1))


def test_read_route_requires_beta_identity_and_owner(monkeypatch):
    owner, other = uuid4(), uuid4()
    monkeypatch.setenv('RENDER','true')
    monkeypatch.setenv('MEAL_AI_BETA','1')
    monkeypatch.setenv('MEAL_AI_BETA_TOKEN',TOKEN)
    monkeypatch.setenv('SHADOW_BETA_OWNER_USER_ID',str(owner))
    calls=[]
    monkeypatch.setattr(routes,'recent_dose_context',lambda **kw: calls.append(kw) or {'window_hours':3,'recorded_doses':[],'user_plan_references':[]})
    app=FastAPI(); app.include_router(routes.router); app.dependency_overrides[get_db]=lambda: object()
    path=f'/decision-sessions/recent-novorapid/{owner}'
    with TestClient(app,base_url='https://testserver') as client:
        assert client.get(path,params={'decision_at':T.isoformat()}).status_code == 401
        assert not calls
        assert client.post('/decision-sessions/auth/session',headers={'Authorization':'Bearer '+TOKEN}).status_code == 200
        r=client.get(path,params={'decision_at':T.isoformat()})
        assert r.status_code == 200 and r.headers['cache-control']=='no-store'
        assert calls[0]['user_id']==owner
        assert client.get(f'/decision-sessions/recent-novorapid/{other}',params={'decision_at':T.isoformat()}).status_code==404
        assert client.get(path,params={'decision_at':T.isoformat()},headers={'Origin':'https://other.invalid'}).status_code==403
        assert len(calls)==1
