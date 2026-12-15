"""Read-only research record retrieval, not a calculation of active insulin."""
from datetime import datetime, timedelta, timezone
from math import isfinite
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.action_plan import ActionPlan
from app.models.decision_session import DecisionSession
from app.models.insulin import InsulinDose

WINDOW_HOURS = 3


def aware_utc(value, *, database=False):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        if not database:
            return None
        # SQLite test driver returns naive UTC; Postgres TIMESTAMPTZ is aware.
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def positive_units(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    try:
        value = float(value)
    except (ValueError, OverflowError):
        return None
    return value if isfinite(value) and value > 0 else None


def merge_recorded_doses(rows, snapshot, decision_at):
    """Merge exact matches only. Flag differing entries in one minute for review."""
    cutoff = decision_at - timedelta(hours=WINDOW_HOURS)
    records = {}

    def add(units, at, source):
        units = positive_units(units)
        if units is None or at is None or not cutoff <= at <= decision_at:
            return
        key = (at, units)
        records.setdefault(key, set()).add(source)

    for units, at in rows:
        add(units, aware_utc(at, database=True), 'INSULIN_LOG')
    if isinstance(snapshot, dict):
        doses = snapshot.get('recent_novorapid')
        if isinstance(doses, list):
            for dose in doses:
                if isinstance(dose, dict):
                    add(dose.get('units'), aware_utc(dose.get('administered_at')), 'PREVIOUS_CONTEXT')
    minute_counts = {}
    for at, units in records:
        minute = at.replace(second=0, microsecond=0)
        minute_counts[minute] = minute_counts.get(minute, 0) + 1
    return [dict(units=units, administered_at=at.isoformat(), sources=sorted(sources),
                 conflict=minute_counts[at.replace(second=0, microsecond=0)] > 1)
            for (at, units), sources in sorted(records.items())]


def recent_dose_context(db: Session, user_id: UUID, decision_at: datetime):
    decision_at = aware_utc(decision_at)
    if decision_at is None:
        raise ValueError('Čas situace musí obsahovat časové pásmo.')
    if decision_at > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise ValueError('Historii nelze načítat pro budoucí situaci.')
    cutoff = decision_at - timedelta(hours=WINDOW_HOURS)
    previous_filter = (
        DecisionSession.user_id == user_id,
        DecisionSession.status.in_(['WAITING_USER_PLAN', 'WAITING_OUTCOME', 'COMPLETED']),
        DecisionSession.decision_at >= cutoff,
        DecisionSession.decision_at < decision_at,
    )
    # The latest noncancelled snapshot only: do not resurrect context removed in a later correction.
    snapshot = db.scalar(select(DecisionSession.input_snapshot).where(*previous_filter)
                         .order_by(DecisionSession.decision_at.desc(), DecisionSession.created_at.desc(), DecisionSession.id.desc()).limit(1))
    rows = db.execute(select(InsulinDose.units, InsulinDose.administered_at).where(
        InsulinDose.user_id == user_id, InsulinDose.insulin_type == 'NOVORAPID',
        InsulinDose.administered_at >= cutoff, InsulinDose.administered_at <= decision_at)).all()
    plans = db.execute(select(DecisionSession.decision_at, ActionPlan.strategy,
                              ActionPlan.first_dose_units, ActionPlan.second_dose_units)
                       .join(ActionPlan, ActionPlan.session_id == DecisionSession.id)
                       .where(*previous_filter, DecisionSession.status.in_(['WAITING_OUTCOME', 'COMPLETED']),
                              ActionPlan.source == 'USER', ActionPlan.status == 'PLAN',
                              ActionPlan.strategy.in_(['SINGLE', 'SPLIT']))
                       .order_by(DecisionSession.decision_at.desc(), DecisionSession.id.desc())).all()
    references = []
    for at, strategy, first, second in plans:
        parts = [{'part': 1, 'units': positive_units(first)}]
        if strategy == 'SPLIT':
            parts.append({'part': 2, 'units': positive_units(second)})
        parts = [p for p in parts if p['units'] is not None]
        if parts:
            references.append({'decision_at': aware_utc(at, database=True).isoformat(),
                               'strategy': strategy, 'parts': parts})
    return {'window_hours': WINDOW_HOURS, 'decision_at': decision_at.isoformat(),
            'recorded_doses': merge_recorded_doses(rows, snapshot, decision_at),
            'user_plan_references': references}
