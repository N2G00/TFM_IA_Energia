MIN_RECOMMEND_CONFIDENCE = 0.65


def evaluar_notificacion(
    signal: dict,
    local_decision: dict,
    cloud_result: dict | None = None
) -> dict:

    local_type = local_decision.get(
        "decision"
    )

    if local_type == "URGENT" and not cloud_result:
        return {
            "notify": True,
            "reason": "evento local urgente",
            "level": "urgent",
            "message": (
                f"Alerta: "
                f"{signal.get('type', 'evento crítico')}."
            ),
            "requires_user_confirmation": False,
        }

    if not isinstance(
        cloud_result,
        dict
    ):
        return {
            "notify": False,
            "reason": "sin resultado cloud",
            "level": None,
            "message": None,
            "requires_user_confirmation": False,
        }

    if not cloud_result.get(
        "ok"
    ):
        return {
            "notify": False,
            "reason": "resultado cloud inválido",
            "level": None,
            "message": None,
            "requires_user_confirmation": False,
        }

    cloud_decision = cloud_result.get(
        "decision"
    )

    try:
        confidence = float(
            cloud_result.get(
                "confidence",
                0
            )
        )
    except (
        TypeError,
        ValueError
    ):
        confidence = 0.0

    if cloud_decision == "NO_ACTION":
        return {
            "notify": False,
            "reason": "cloud decidió no actuar",
            "level": None,
            "message": None,
            "requires_user_confirmation": False,
        }

    if (
        cloud_decision == "RECOMMEND"
        and confidence
        < MIN_RECOMMEND_CONFIDENCE
    ):
        return {
            "notify": False,
            "reason": "confianza insuficiente",
            "level": None,
            "message": None,
            "requires_user_confirmation": False,
        }

    if cloud_decision not in {
        "RECOMMEND",
        "ALERT",
    }:
        return {
            "notify": False,
            "reason": "decisión cloud no soportada",
            "level": None,
            "message": None,
            "requires_user_confirmation": False,
        }

    summary = cloud_result.get(
        "summary"
    )

    action = cloud_result.get(
        "suggested_action"
    )

    requires_confirmation = bool(
        cloud_result.get(
            "requires_user_confirmation",
            True
        )
    )

    parts = []

    if summary:
        parts.append(
            str(summary).strip()
        )

    if action:
        parts.append(
            f"Sugerencia: "
            f"{str(action).strip()}"
        )

    if requires_confirmation:
        parts.append(
            "No realizaré ninguna acción "
            "sin tu confirmación."
        )

    message = "\n\n".join(
        parts
    )

    if not message:
        return {
            "notify": False,
            "reason": "mensaje vacío",
            "level": None,
            "message": None,
            "requires_user_confirmation": False,
        }

    return {
        "notify": True,
        "reason": (
            "recomendación relevante"
            if cloud_decision == "RECOMMEND"
            else "alerta cloud"
        ),
        "level": (
            "recommendation"
            if cloud_decision == "RECOMMEND"
            else "alert"
        ),
        "message": message,
        "requires_user_confirmation": (
            requires_confirmation
        ),
        "confidence": confidence,
    }