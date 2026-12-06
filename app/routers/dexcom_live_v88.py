"""Private, read-only Dexcom LIVE page. Requires the Meal AI V8.7 beta session."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from app.routers.meal_ai_v8 import _access
from app.services import dexcom_share_live_v88 as source
from app.services import dexcom_outcome_v90 as outcome_source

router = APIRouter(prefix='/meal-ai', tags=['Private Dexcom LIVE research beta'])
PAGE = Path(__file__).resolve().parents[1] / 'static' / 'dexcom_live_v88.html'


@router.get('/live-dexcom', include_in_schema=False)
def live_page(request: Request):
    # A cross-site first navigation may omit SameSite=Strict cookies.
    # Only the public HTML shell is served here; /api/live-dexcom remains private.
    _access(request, private=False)
    return FileResponse(PAGE, media_type='text/html', headers={
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'",
    })


@router.get('/api/live-dexcom')
async def live_data(request: Request):
    _access(request)
    if not source.live_configured():
        raise HTTPException(503, 'Dexcom LIVE není nastavený. Zkontroluj soukromé proměnné Renderu.')
    try:
        return await run_in_threadpool(source.get_snapshot)
    except source.DexcomLiveError as exc:
        raise HTTPException(503, str(exc)) from None


# DEXCOM_OUTCOME_V90: read-only matched outcome times, authorized by beta cookie.
@router.post('/api/live-dexcom/outcome')
async def live_outcome_data(request: Request):
    _access(request)
    if not source.live_configured():
        raise HTTPException(503, 'Dexcom LIVE není nastavený.')
    body = await request.body()
    if len(body) > 256:
        raise HTTPException(400, 'Neplatný čas začátku situace.')
    try:
        import json
        payload = json.loads(body)
        when = payload.get('decision_at') if isinstance(payload, dict) else None
    except (ValueError, UnicodeDecodeError, TypeError):
        when = None
    if not isinstance(when, str):
        raise HTTPException(400, 'Neplatný čas začátku situace.')
    try:
        result = await run_in_threadpool(outcome_source.get_outcome_snapshot, when)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except source.DexcomLiveError as exc:
        raise HTTPException(503, str(exc)) from None
    from fastapi.responses import JSONResponse
    return JSONResponse(result, headers={'Cache-Control': 'no-store'})


# SHADOW_FOOD_RESEARCH_RENDER_V2
# User-specific research counts are NOT added to the unprotected
# /decision-sessions/{id} response. They are released only after the outcome
# and only to a valid private Meal AI beta cookie.
@router.get('/api/shadow-food/{session_id}', include_in_schema=False)
def private_shadow_food_result(session_id: str, request: Request):
    import os
    import uuid

    from fastapi.responses import JSONResponse
    from sqlalchemy import select
    from app.database import SessionLocal
    from app.models.action_plan import ActionPlan
    from app.models.decision_session import DecisionSession

    _access(request)
    try:
        uid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(404, 'Situace nebyla nalezena.') from None

    if os.getenv('SHADOW_FOOD_RESEARCH_ENABLED', '').strip().lower() not in ('1', 'true', 'yes'):
        raise HTTPException(404, 'Výzkumný modul není zapnutý.')

    owner_id = os.getenv('SHADOW_FOOD_RESEARCH_OWNER_USER_ID', '').strip().lower()
    if not owner_id:
        raise HTTPException(404, 'Výzkumný modul není dostupný.')

    with SessionLocal() as db:
        session = db.get(DecisionSession, uid)
        if (
            session is None
            or str(session.user_id).lower() != owner_id
            or session.status != 'COMPLETED'
        ):
            # Never disclose whether an inaccessible or still blinded session exists.
            raise HTTPException(404, 'Výsledek ještě není dostupný.')

        plan = db.scalar(
            select(ActionPlan).where(
                ActionPlan.session_id == uid,
                ActionPlan.source == 'SYSTEM_SHADOW',
            )
        )
        if plan is None or plan.revealed_at is None:
            raise HTTPException(404, 'Výsledek ještě není dostupný.')

        evidence = plan.evidence_snapshot
        food = (
            evidence.get('food_pattern_research')
            if isinstance(evidence, dict) else None
        )
        if not isinstance(food, dict):
            raise HTTPException(
                404, 'Tato starší situace nemá výzkumný výsledek.'
            )

        # Only known, count-based keys. Never output personal meal text,
        # time series, dose values, names or raw historical episodes.
        observed = food.get('observed_dosing_behavior')
        if not isinstance(observed, dict):
            raise HTTPException(404, 'Výzkumný výsledek není k dispozici.')

        fields = (
            'observed_pattern',
            'scope',
            'eligible_category_cases',
            'comparable_cases',
            'single_recorded_dose_cases',
            'candidate_split_cases',
            'small_second_dose_ambiguous_cases',
            'late_correction_candidate_cases_not_counted_as_split',
            'early_two_dose_recorded_fraction',
        )
        result = {
            'research_only': True,
            'data_status': str(food.get('data_status') or ''),
            'food_group': str(food.get('food_group') or ''),
            'observed': {key: observed.get(key) for key in fields},
            'treatment_recommendation': None,
        }

    return JSONResponse(
        result,
        headers={
            'Cache-Control': 'no-store, private',
            'Vary': 'Cookie',
            'X-Content-Type-Options': 'nosniff',
            'Referrer-Policy': 'no-referrer',
        },
    )


# SHADOW_ADAPTIVE_WEB_V3
# Aggregate-only research from completed, revealed decisions, protected
# by the existing private Meal AI beta login and explicit user ownership.
@router.get('/api/shadow-adaptive/{session_id}', include_in_schema=False)
def private_shadow_adaptive_result(session_id: str, request: Request):
    import os
    import uuid

    from fastapi.responses import JSONResponse
    from sqlalchemy import select
    from app.database import SessionLocal
    from app.models.action_plan import ActionPlan
    from app.models.decision_session import DecisionSession

    _access(request)
    try:
        uid = uuid.UUID(session_id)
    except ValueError:
        raise HTTPException(404, 'Situace nebyla nalezena.') from None

    enabled_archive = os.getenv('SHADOW_ADAPTIVE_ARCHIVE_ENABLED', '').strip().lower() in ('1', 'true', 'yes')
    enabled_live = os.getenv('SHADOW_ADAPTIVE_RESEARCH_ENABLED', '').strip().lower() in ('1', 'true', 'yes')
    owner_id = os.getenv('SHADOW_ADAPTIVE_RESEARCH_OWNER_USER_ID', '').strip().lower()
    if not owner_id or not (enabled_archive or enabled_live):
        raise HTTPException(404, 'Adaptivní výzkum není dostupný.')

    with SessionLocal() as db:
        session = db.get(DecisionSession, uid)
        if (
            session is None
            or str(session.user_id).lower() != owner_id
            or session.status != 'COMPLETED'
        ):
            raise HTTPException(404, 'Výsledek není dostupný.')

        plan = db.scalar(
            select(ActionPlan).where(
                ActionPlan.session_id == uid,
                ActionPlan.source == 'SYSTEM_SHADOW',
            )
        )
        if plan is None or plan.revealed_at is None:
            raise HTTPException(404, 'Výsledek není dostupný.')

        evidence = plan.evidence_snapshot
        evidence = evidence if isinstance(evidence, dict) else {}
        archive = evidence.get('adaptive_archive_research') if enabled_archive else None
        learning = evidence.get('adaptive_learning_research') if enabled_live else None

        def nonnegative_count(value):
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
            return None

        def get_counts(value, names):
            data = value if isinstance(value, dict) else {}
            return {key: nonnegative_count(data.get(key)) for key in names}

        archive_output = None
        if isinstance(archive, dict):
            patterns = (
                'ONE_DOSE', 'SPLIT_CANDIDATE',
                'SMALL_SECOND_DOSE_AMBIGUOUS',
                'CORRECTION_CANDIDATE_AFTER_MALO',
            )
            outcomes = (
                'cgm_followup', 'low_cgm_observed',
                'very_low_cgm_observed', 'high_cgm_at_180',
                'feedback_malo', 'feedback_akorat', 'feedback_moc',
            )
            raw_outcomes = archive.get('observed_outcomes_by_pattern')
            raw_outcomes = raw_outcomes if isinstance(raw_outcomes, dict) else {}
            archive_output = {
                'status': str(archive.get('status') or ''),
                'context': str(archive.get('context') or ''),
                'food_group': str(archive.get('food_group') or ''),
                'scope': str(archive.get('scope') or ''),
                'comparable_cases': nonnegative_count(archive.get('comparable_cases')),
                'cgm_outcome_coverage': nonnegative_count(archive.get('cgm_outcome_coverage')),
                'observed_plan_patterns': get_counts(
                    archive.get('observed_plan_patterns'), patterns
                ),
                'observed_outcomes_by_pattern': {
                    key: get_counts(raw_outcomes.get(key), outcomes)
                    for key in patterns
                },
            }

        learning_output = None
        if isinstance(learning, dict):
            learning_output = {
                'status': str(learning.get('status') or ''),
                'context': str(learning.get('context') or ''),
                'comparable_cases': nonnegative_count(learning.get('comparable_cases')),
                'observed_plan_strategies': get_counts(
                    learning.get('observed_plan_strategies'),
                    ('SINGLE', 'SPLIT', 'OTHER_OR_UNKNOWN'),
                ),
                'observed_outcomes': get_counts(
                    learning.get('observed_outcomes'),
                    ('low_recorded', 'high_recorded',
                     'neither_flagged_with_followup', 'insufficient_followup'),
                ),
            }

        if archive_output is None and learning_output is None:
            raise HTTPException(404, 'Tato situace nemá adaptivní výzkumný výsledek.')

        response = {
            'research_only': True,
            'not_a_dosing_recommendation': True,
            'adaptive_archive': archive_output,
            'adaptive_new_sessions': learning_output,
            'treatment_recommendation': None,
        }

    return JSONResponse(response, headers={
        'Cache-Control': 'no-store, private',
        'Vary': 'Cookie',
        'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer',
    })
