from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.action_plan import ActionPlan
from app.models.decision_session import (
    DecisionSession,
)
from app.services.meal_shadow_engine_v25 import (
    estimate_meal_linked_shadow_action,
)
from app.services.predose_shadow_engine import (
    estimate_unlinked_shadow_action,
)
from app.services.shadow_food_research_integration import (
    attach_food_pattern_research,
)
from app.services.shadow_adaptive_learning_v1 import (
    attach_adaptive_research,
)
from app.services.shadow_adaptive_archive_v2 import (
    attach_archive_outcome_research,
)
from app.services.shadow_outcome_learning_v4 import (
    attach_learned_outcome_research,
)
from app.services.shadow_feedback_learning_v5 import (
    attach_feedback_learning_v5,
)


NO_MEAL_MODEL_VERSION = "SHADOW_V1_1"
MEAL_MODEL_VERSION = "SHADOW_V2_5_MEAL_1"
ROUTER_VERSION = "SHADOW_V2_5_FULL_CONTEXT_1"

MODEL_VERSION = NO_MEAL_MODEL_VERSION


def classify_shadow_v1(
    input_snapshot: dict,
) -> dict:
    planned_meal = input_snapshot.get(
        "planned_meal"
    )

    if planned_meal is not None:
        return {
            "action":
                "ABSTAIN",

            "abstain_reason":
                "MEAL_CONTEXT_NOT_SUPPORTED_V1",
        }

    return {
        "action":
            "RUN_ESTIMATOR",

        "abstain_reason":
            None,
    }


def classify_shadow_v2(
    input_snapshot: dict,
) -> dict:
    planned_meal = input_snapshot.get(
        "planned_meal"
    )

    if planned_meal is not None:
        return {
            "action":
                "RUN_MEAL_ESTIMATOR",

            "model_version":
                MEAL_MODEL_VERSION,

            "router_version":
                ROUTER_VERSION,

            "abstain_reason":
                None,
        }

    return {
        "action":
            "RUN_UNLINKED_ESTIMATOR",

        "model_version":
            NO_MEAL_MODEL_VERSION,

        "router_version":
            ROUTER_VERSION,

        "abstain_reason":
            None,
    }


def _create_action_plan_from_result(
    session: DecisionSession,
    result: dict,
    fallback_model_version: str,
) -> ActionPlan:
    model_version = (
        result.get(
            "model_version"
        )
        or fallback_model_version
    )

    if (
        result[
            "status"
        ]
        == "ESTIMATED"
    ):
        estimated_units = float(
            result[
                "estimated_units"
            ]
        )

        return ActionPlan(
            session_id=
                session.id,

            source=
                "SYSTEM_SHADOW",

            status=
                "PLAN",

            strategy=
                "SINGLE",

            total_novorapid_units=
                estimated_units,

            prebolus_minutes=
                None,

            first_dose_units=
                estimated_units,

            second_dose_units=
                None,

            second_dose_delay_minutes=
                None,

            model_version=
                model_version,

            confidence_score=
                None,

            confidence_level=
                None,

            support_count=
                result[
                    "support_count"
                ],

            strongest_evidence=
                result[
                    "strongest_evidence"
                ],

            average_evidence=
                result[
                    "average_evidence"
                ],

            evidence_snapshot=
                result[
                    "evidence_snapshot"
                ],

            abstain_reason=
                None,

            revealed_at=
                None,
        )

    return ActionPlan(
        session_id=
            session.id,

        source=
            "SYSTEM_SHADOW",

        status=
            "ABSTAIN",

        strategy=
            None,

        total_novorapid_units=
            None,

        prebolus_minutes=
            None,

        first_dose_units=
            None,

        second_dose_units=
            None,

        second_dose_delay_minutes=
            None,

        model_version=
            model_version,

        confidence_score=
            None,

        confidence_level=
            None,

        support_count=
            result[
                "support_count"
            ],

        strongest_evidence=
            result[
                "strongest_evidence"
            ],

        average_evidence=
            result[
                "average_evidence"
            ],

        evidence_snapshot=
            result[
                "evidence_snapshot"
            ],

        abstain_reason=
            result[
                "abstain_reason"
            ],

        revealed_at=
            None,
    )


def create_system_shadow_plan(
    db: Session,
    session: DecisionSession,
) -> ActionPlan:
    existing = db.scalar(
        select(
            ActionPlan
        )
        .where(
            ActionPlan.session_id
            == session.id,

            ActionPlan.source
            == "SYSTEM_SHADOW",
        )
    )

    if existing is not None:
        return existing

    classification = (
        classify_shadow_v2(
            session.input_snapshot
        )
    )

    if (
        classification[
            "action"
        ]
        == "RUN_MEAL_ESTIMATOR"
    ):
        result = (
            estimate_meal_linked_shadow_action(
                db=db,

                user_id=
                    session.user_id,

                input_snapshot=
                    session.input_snapshot,
            )
        )

        # Only attach descriptive research metadata. The
        # estimator's status, strategy, units and timing
        # remain completely unchanged.
        result = attach_food_pattern_research(
            result=result,
            user_id=session.user_id,
            input_snapshot=session.input_snapshot,
        )

    else:
        result = (
            estimate_unlinked_shadow_action(
                db=db,

                user_id=
                    session.user_id,

                input_snapshot=
                    session.input_snapshot,
            )
        )

    # Historical outcomes from previous completed sessions are attached
    # only as research evidence. This never changes the chosen action,
    # insulin units, SINGLE/SPLIT strategy or timing.
    result = attach_adaptive_research(
        db=db,
        result=result,
        user_id=session.user_id,
        decision_at=session.decision_at,
        input_snapshot=session.input_snapshot,
    )

    # Private aggregate of the older Dexcom archive, when explicitly enabled.
    # This is descriptive evidence only; result status/units/strategy stay intact.
    result = attach_archive_outcome_research(
        result=result,
        user_id=session.user_id,
        decision_at=session.decision_at,
        input_snapshot=session.input_snapshot,
    )

    # V4 supervised outcome feedback research – unchanged estimator plan.
    result = attach_learned_outcome_research(
        result=result,
        user_id=session.user_id,
        decision_at=session.decision_at,
        input_snapshot=session.input_snapshot,
    )

    # V5: deterministic replay of explicit feedback from earlier sessions.
    # Research metadata only: it never changes the estimator output.
    result = attach_feedback_learning_v5(
        db=db,
        result=result,
        user_id=session.user_id,
        decision_at=session.decision_at,
        input_snapshot=session.input_snapshot,
    )

    plan = (
        _create_action_plan_from_result(
            session=session,

            result=result,

            fallback_model_version=
                classification[
                    "model_version"
                ],
        )
    )

    db.add(
        plan
    )

    return plan