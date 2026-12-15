"""Synthetic, DB-free regression tests for correction state transitions."""
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.schemas.decision import ActionPlanCreate, DecisionSessionCreate
from app.services import decision_sessions as service


class FakeDB:
    def __init__(self, *, status='WAITING_OUTCOME', outcome=None, revealed=False):
        self.user_id = uuid4()
        self.session = SimpleNamespace(id=uuid4(), user_id=self.user_id, status=status,
                                       input_snapshot={'original': True})
        self.shadow = SimpleNamespace(revealed_at=datetime.now(timezone.utc) if revealed else None)
        self.plan = SimpleNamespace(status='PLAN', strategy='SINGLE', total_novorapid_units=1.0,
                                    prebolus_minutes=None, first_dose_units=1.0, second_dose_units=None,
                                    second_dose_delay_minutes=None, evidence_snapshot=None)
        self.outcome = outcome
        self.scalar_results = iter([self.outcome, self.shadow, self.plan])
        self.commits = 0
        self.added = []
        self.locked = False

    def get(self, model, key, **kwargs):
        if model is service.User:
            return object() if key == self.user_id else None
        assert model is service.DecisionSession
        self.locked = kwargs.get('with_for_update') is True
        return self.session if key == self.session.id else None

    def scalar(self, query):
        return next(self.scalar_results)

    def add(self, obj):
        self.added.append(obj)
        obj.id = uuid4()

    def flush(self):
        pass

    def commit(self):
        self.commits += 1

    def refresh(self, obj):
        pass


def plan(units=2):
    return ActionPlanCreate(strategy='SINGLE', total_novorapid_units=units, first_dose_units=units)


def snapshot(db):
    return DecisionSessionCreate(user_id=db.user_id, decision_at=datetime.now(timezone.utc),
                                 glucose={'current': 7.0})


def test_plan_correction_preserves_shadow_and_records_original():
    db = FakeDB()
    result = service.revise_user_action_plan(db, db.session.id, db.user_id, plan())
    assert result is db.plan
    assert db.locked and db.commits == 1
    assert db.session.status == 'WAITING_OUTCOME'
    assert db.session.input_snapshot == {'original': True}
    assert db.shadow.revealed_at is None
    assert db.plan.total_novorapid_units == 2
    assert db.plan.evidence_snapshot['record_corrections'][0]['previous_record']['total_novorapid_units'] == 1
    assert db.plan.evidence_snapshot['record_corrections'][0]['retrospective'] is True
    assert db.added == []


def test_identical_plan_does_not_create_revision():
    db = FakeDB()
    service.revise_user_action_plan(db, db.session.id, db.user_id, plan(1))
    assert db.plan.evidence_snapshot is None


@pytest.mark.parametrize('status', ['COMPLETED', 'CANCELLED', 'WAITING_USER_PLAN'])
def test_plan_correction_rejects_wrong_state(status):
    db = FakeDB(status=status)
    with pytest.raises(RuntimeError):
        service.revise_user_action_plan(db, db.session.id, db.user_id, plan())
    assert db.commits == 0


@pytest.mark.parametrize('kwargs', [{'revealed': True}, {'outcome': object()}])
def test_correction_rejects_reveal_or_existing_outcome(kwargs):
    db = FakeDB(**kwargs)
    with pytest.raises(RuntimeError):
        service.revise_user_action_plan(db, db.session.id, db.user_id, plan())
    assert db.commits == 0


def test_correction_rejects_other_owner():
    db = FakeDB()
    with pytest.raises(KeyError):
        service.revise_user_action_plan(db, db.session.id, uuid4(), plan())
    assert db.commits == 0


@pytest.mark.parametrize('status', ['WAITING_USER_PLAN', 'WAITING_OUTCOME'])
def test_replacement_retains_original_and_commits_once(monkeypatch, status):
    db = FakeDB(status=status)
    calls = []
    def create_shadow(*, db, session):
        assert db.session.status == status
        calls.append(session.id)
    monkeypatch.setattr(service, 'create_system_shadow_plan', create_shadow)
    result = service.create_decision_session(db, snapshot(db), replaces_session_id=db.session.id)
    assert db.locked and db.commits == 1
    assert db.session.status == 'CANCELLED'
    assert db.session.input_snapshot == {'original': True}
    assert result.status == 'WAITING_USER_PLAN'
    assert result.id != db.session.id
    assert result.input_snapshot['record_correction']['replaces_session_id'] == str(db.session.id)
    assert result.input_snapshot['record_correction']['retrospective'] is True
    assert calls == [result.id]


def test_failed_shadow_generation_does_not_cancel_original(monkeypatch):
    db = FakeDB()
    def fail(**kwargs):
        raise RuntimeError('synthetic failure')
    monkeypatch.setattr(service, 'create_system_shadow_plan', fail)
    with pytest.raises(RuntimeError, match='synthetic failure'):
        service.create_decision_session(db, snapshot(db), replaces_session_id=db.session.id)
    assert db.session.status == 'WAITING_OUTCOME'
    assert db.commits == 0


def test_replacement_rejects_cancelled_record():
    db = FakeDB(status='CANCELLED')
    with pytest.raises(RuntimeError):
        service.create_decision_session(db, snapshot(db), replaces_session_id=db.session.id)
    assert db.commits == 0 and not db.added
