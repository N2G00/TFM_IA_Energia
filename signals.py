"""
Declarative signal detection.

Both detectors below are purely data-driven: they only ever act on
what a capability's own resolved profile already declares
(`detection` / `policy`, produced by semantic.py + device_profiles.py
from either a builtin mapping or a learned, LLM-proposed and
Python-validated profile). Nothing here hardcodes a capability name,
a numeric threshold, or a pairing between two device types.

Cross-device situations (e.g. "TV drawing power + no occupancy for a
while", "AC cooling but temperature not falling") are deliberately
NOT detected here with a dedicated Python rule - that job now belongs
to Scene Sentinel, which reasons over a real area scene with temporal
evidence and can notice relationships nobody hardcoded. See
engine/scene.py.
"""

from datetime import datetime, timezone

from policy_engine import evaluar_regla


def _ahora_utc():
    return datetime.now(timezone.utc)


def _numero(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _area_key(data: dict):
    return data.get("area_id") or data.get("area_name")


def _assessment(
    severity="low",
    confidence=1.0,
    persistence="current",
    energy_impact="none",
    comfort_impact="none",
    user_relevance="low",
):
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        confidence = 0.5
    confidence = max(0.0, min(confidence, 1.0))

    return {
        "severity": severity,
        "confidence": round(confidence, 2),
        "persistence": persistence,
        "energy_impact": energy_impact,
        "comfort_impact": comfort_impact,
        "user_relevance": user_relevance,
    }


def _normalizar_assessment(assessment):
    if not isinstance(assessment, dict):
        assessment = {}
    return _assessment(
        severity=assessment.get("severity", "low"),
        confidence=assessment.get("confidence", 0.5),
        persistence=assessment.get("persistence", "current"),
        energy_impact=assessment.get("energy_impact", "none"),
        comfort_impact=assessment.get("comfort_impact", "none"),
        user_relevance=assessment.get("user_relevance", "low"),
    )


def _assessment_from_policy(policy: dict):
    priority = str(policy.get("priority", "normal")).lower()
    severity = {"critical": "critical", "high": "high", "normal": "medium", "low": "low"}.get(priority, "medium")
    confidence = _numero(policy.get("confidence"))
    if confidence is None:
        confidence = 0.9

    return _assessment(
        severity=severity,
        confidence=confidence,
        persistence="immediate" if policy.get("type") == "immediate" else "contextual",
        energy_impact=policy.get("energy_impact", "unknown"),
        comfort_impact=policy.get("comfort_impact", "unknown"),
        user_relevance=policy.get("user_relevance", "high" if priority in {"critical", "high"} else "medium"),
    )


def _crear_senal(
    signal_type: str,
    area_id=None,
    area_name=None,
    entity_id=None,
    device_id=None,
    device_name=None,
    facts=None,
    assessment=None,
):
    area_key = area_id or area_name or "sin_area"
    subject = entity_id or device_id or area_key
    signal_id = f"{signal_type}:{area_key}:{subject}"

    return {
        "signal_id": signal_id,
        "type": signal_type,
        "area": {"id": area_id, "name": area_name},
        "device": {"id": device_id, "name": device_name},
        "entity_id": entity_id,
        "facts": facts or {},
        "assessment": _normalizar_assessment(assessment),
    }


def _detectar_reglas_declarativas(estado_actual: dict, historial: dict, ahora):
    señales = []
    for entity_id, obs in estado_actual.items():
        profile_id = obs.get("profile_id")
        detection = obs.get("detection")
        if not profile_id or not isinstance(detection, dict):
            continue

        resultado = evaluar_regla(
            observacion=obs,
            historial=list(historial.get(entity_id, [])),
            regla=detection,
            ahora=ahora,
        )
        if not resultado.get("matched"):
            continue

        facts = dict(resultado.get("facts", {}))
        facts.update({
            "capability": obs.get("capability"),
            "category": obs.get("category"),
            "profile_id": profile_id,
        })

        señales.append(_crear_senal(
            signal_type=resultado.get("signal_type", "GENERIC_POLICY_MATCH"),
            area_id=obs.get("area_id"),
            area_name=obs.get("area_name"),
            entity_id=entity_id,
            device_id=obs.get("device_id"),
            device_name=obs.get("device_name"),
            facts=facts,
            assessment=resultado.get("assessment", {}),
        ))

    return señales


def _detectar_politicas_perfil(estado_actual: dict):
    señales = []
    for entity_id, obs in estado_actual.items():
        policy = obs.get("policy")
        profile_id = obs.get("profile_id")
        if not profile_id or not isinstance(policy, dict):
            continue
        if policy.get("type") != "immediate":
            continue

        signal_type = policy.get("signal_type")
        activation_value = policy.get("activation_value")
        current_value = obs.get("value")
        if current_value != activation_value:
            continue
        if not signal_type:
            continue

        señales.append(_crear_senal(
            signal_type=signal_type,
            area_id=obs.get("area_id"),
            area_name=obs.get("area_name"),
            entity_id=entity_id,
            device_id=obs.get("device_id"),
            device_name=obs.get("device_name"),
            facts={
                "value": current_value,
                "capability": obs.get("capability"),
                "category": obs.get("category"),
                "priority": policy.get("priority", "normal"),
                "profile_id": profile_id,
            },
            assessment=_assessment_from_policy(policy),
        ))

    return señales


def detectar_senales(estado_actual: dict, historial: dict, ahora=None):
    if ahora is None:
        ahora = _ahora_utc()

    señales = []
    señales.extend(_detectar_reglas_declarativas(estado_actual, historial, ahora))
    señales.extend(_detectar_politicas_perfil(estado_actual))

    return señales
