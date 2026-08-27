from datetime import datetime, timezone


IGNORE = "IGNORE"
KEEP_LOCAL = "KEEP_LOCAL"
CLOUD_REASONING = "CLOUD_REASONING"
URGENT = "URGENT"


def _ahora_iso():

    return datetime.now(
        timezone.utc
    ).isoformat()


def _assessment(
    signal: dict
) -> dict:

    assessment = signal.get(
        "assessment"
    )

    if not isinstance(
        assessment,
        dict
    ):
        assessment = {}

    try:
        confidence = float(
            assessment.get(
                "confidence",
                0.5
            )
        )

    except (
        TypeError,
        ValueError
    ):
        confidence = 0.5

    confidence = max(
        0.0,
        min(
            confidence,
            1.0
        )
    )

    return {
        "severity": str(
            assessment.get(
                "severity",
                "low"
            )
        ).lower(),

        "confidence": confidence,

        "persistence": str(
            assessment.get(
                "persistence",
                "current"
            )
        ).lower(),

        "energy_impact": str(
            assessment.get(
                "energy_impact",
                "none"
            )
        ).lower(),

        "comfort_impact": str(
            assessment.get(
                "comfort_impact",
                "none"
            )
        ).lower(),

        "user_relevance": str(
            assessment.get(
                "user_relevance",
                "low"
            )
        ).lower(),
    }


def decidir_senal(
    signal: dict
) -> dict:

    if not isinstance(
        signal,
        dict
    ):

        return {
            "decision": IGNORE,
            "reason": "signal inválida",
            "should_call_cloud": False,
        }

    signal_type = signal.get(
        "type"
    )

    if not signal_type:

        return {
            "decision": IGNORE,
            "reason": "signal sin type",
            "should_call_cloud": False,
        }

    assessment = _assessment(
        signal
    )

    severity = assessment[
        "severity"
    ]

    confidence = assessment[
        "confidence"
    ]

    persistence = assessment[
        "persistence"
    ]

    energy_impact = assessment[
        "energy_impact"
    ]

    comfort_impact = assessment[
        "comfort_impact"
    ]

    user_relevance = assessment[
        "user_relevance"
    ]

    if (
        severity == "critical"
        and confidence >= 0.5
    ):

        decision = URGENT
        reason = (
            "severidad crítica "
            "con confianza suficiente"
        )

    elif severity == "critical":

        decision = CLOUD_REASONING
        reason = (
            "posible situación crítica "
            "con baja confianza"
        )

    elif (
        severity == "high"
        and confidence >= 0.5
    ):

        decision = CLOUD_REASONING
        reason = (
            "severidad alta "
            "con confianza suficiente"
        )

    elif (
        user_relevance == "high"
        and confidence >= 0.7
    ):

        decision = CLOUD_REASONING
        reason = (
            "alta relevancia para el usuario"
        )

    elif (
        energy_impact
        in {
            "medium",
            "high",
        }
        and persistence
        in {
            "sustained",
            "trend",
        }
        and confidence >= 0.7
    ):

        decision = CLOUD_REASONING
        reason = (
            "impacto energético relevante "
            "y condición persistente"
        )

    elif (
        comfort_impact == "high"
        and persistence == "sustained"
        and confidence >= 0.8
        and user_relevance
        in {
            "medium",
            "high",
        }
    ):

        decision = CLOUD_REASONING
        reason = (
            "impacto elevado en confort "
            "y condición persistente"
        )

    else:

        decision = KEEP_LOCAL
        reason = (
            "señal gestionable localmente"
        )

    return {
        "signal_id": signal.get(
            "signal_id"
        ),

        "signal_type": signal_type,

        "assessment": assessment,

        "decision": decision,

        "should_call_cloud": (
            decision
            in {
                CLOUD_REASONING,
                URGENT,
            }
        ),

        "reason": reason,

        "decided_at": _ahora_iso(),
    }