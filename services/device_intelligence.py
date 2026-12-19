import hashlib
import json
import os
import requests

from datetime import datetime, timezone

from app_config import db
from services.context import obtener_contexto_hogar

ALLOWED_VALUE_TYPES = {"numeric", "boolean", "categorical", "text", "unknown"}
ALLOWED_SAFETY_SEMANTICS = {"none", "measurement", "explicit_alarm", "unknown"}
ALLOWED_RELATIONSHIP_EVIDENCE = {"metadata", "semantic_inference"}
MONITORING_FIELDS = {"watch_state_changes", "watch_rate_of_change", "watch_persistence", "watch_baseline_deviation"}

INTELLIGENCE_VERSION = 1

DEVICE_INTELLIGENCE_URL = os.getenv(
    "DEVICE_INTELLIGENCE_URL",
    "http://localhost:5678/webhook/device-intelligence",
)

def _error(error: str, **details) -> dict:
    return {"ok": False, "error": error, **details}


def _valid_string(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_confidence(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1


def _valid_string_list(value) -> bool:
    return isinstance(value, list) and all(_valid_string(item) for item in value)


def _convertir_valor_ha(entity: dict):
    state = entity.get("state")
    if state is None:
        return None

    domain = entity.get("domain")
    if domain == "binary_sensor":
        if state == "on":
            return True
        if state == "off":
            return False

    if domain == "sensor":
        try:
            return float(state)
        except (TypeError, ValueError):
            pass

    return state


def _fingerprint_metadata(dispositivo: dict) -> str:
    entidades = []
    for entity in dispositivo.get("entities", []):
        attrs = entity.get("attributes", {})
        entidades.append({
            "entity_id": entity.get("entity_id"),
            "domain": entity.get("domain"),
            "device_class": entity.get("device_class"),
            "state_class": entity.get("state_class"),
            "unit": entity.get("unit"),
            "options": attrs.get("options"),
        })

    estructura = {
        "manufacturer": dispositivo.get("manufacturer"),
        "model": dispositivo.get("model"),
        "source_type": dispositivo.get("source_type"),
        "entities": sorted(entidades, key=lambda item: item.get("entity_id") or ""),
    }

    raw = json.dumps(estructura, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def obtener_metadata_dispositivo(chat_id: str, entity_id: str) -> dict:
    raw_result = obtener_contexto_hogar(chat_id)
    raw = json.loads(raw_result) if isinstance(raw_result, str) else raw_result

    if raw.get("status") != "SUCCESS":
        return {"status": raw.get("status", "ERROR"), "message": raw.get("message")}

    for device in raw.get("devices", []):
        entities = device.get("entities", [])
        if not any(entity.get("entity_id") == entity_id for entity in entities):
            continue

        result_entities = []
        for entity in entities:
            current_entity_id = entity.get("entity_id")
            if not current_entity_id:
                continue

            domain = entity.get("domain") or current_entity_id.split(".", 1)[0]
            result_entities.append({
                "entity_id": current_entity_id,
                "name": entity.get("nombre"),
                "domain": domain,
                "device_class": entity.get("device_class"),
                "state_class": entity.get("state_class"),
                "unit": entity.get("unit"),
                "value": _convertir_valor_ha(entity),
                "available": entity.get("available"),
                "attributes": entity.get("attributes", {}),
            })

        return {
            "status": "SUCCESS",
            "device": {
                "device_id": device.get("device_id"),
                "manufacturer": device.get("fabricante"),
                "model": device.get("modelo"),
                "name": device.get("nombre"),
                "area": {"id": device.get("area_id"), "name": device.get("area_name")},
                "source_type": device.get("source_type"),
                "entities": result_entities,
            },
        }

    return {"status": "DEVICE_NOT_FOUND", "entity_id": entity_id}


def validar_perfil_dispositivo(perfil: dict, dispositivo: dict | None = None) -> dict:
    if not isinstance(perfil, dict):
        return _error("PROFILE_NOT_OBJECT")

    if not _valid_string(perfil.get("device_summary")):
        return _error("INVALID_DEVICE_SUMMARY")

    capacidades = perfil.get("capabilities")
    if not isinstance(capacidades, list):
        return _error("CAPABILITIES_NOT_LIST")

    entidades = set()
    for index, capability in enumerate(capacidades):
        if not isinstance(capability, dict):
            return _error("INVALID_CAPABILITY", index=index)

        entity_id = capability.get("entity_id")
        if not _valid_string(entity_id) or "." not in entity_id:
            return _error("INVALID_ENTITY_ID", index=index)
        if entity_id in entidades:
            return _error("DUPLICATE_ENTITY_ID", entity_id=entity_id)
        entidades.add(entity_id)

        if not _valid_string(capability.get("semantic_name")):
            return _error("INVALID_SEMANTIC_NAME", index=index)
        if capability.get("value_type") not in ALLOWED_VALUE_TYPES:
            return _error("INVALID_VALUE_TYPE", index=index)

        unit = capability.get("unit")
        if unit is not None and not isinstance(unit, str):
            return _error("INVALID_UNIT", index=index)

        if not _valid_string_list(capability.get("roles", [])):
            return _error("INVALID_ROLES", index=index)

        monitoring = capability.get("monitoring")
        if not isinstance(monitoring, dict):
            return _error("INVALID_MONITORING", index=index)
        for field in MONITORING_FIELDS:
            if not isinstance(monitoring.get(field), bool):
                return _error("INVALID_MONITORING_FIELD", index=index, field=field)

        safety = capability.get("safety")
        if not isinstance(safety, dict):
            return _error("INVALID_SAFETY", index=index)
        if safety.get("semantics") not in ALLOWED_SAFETY_SEMANTICS:
            return _error("INVALID_SAFETY_SEMANTICS", index=index)
        if not isinstance(safety.get("requires_trusted_policy"), bool):
            return _error("INVALID_POLICY_REQUIREMENT", index=index)

        if not _valid_confidence(capability.get("confidence")):
            return _error("INVALID_CONFIDENCE", index=index)

    if dispositivo is not None:
        esperadas = {
            entity.get("entity_id") for entity in dispositivo.get("entities", []) if entity.get("entity_id")
        }
        inventadas = sorted(entidades - esperadas)
        omitidas = sorted(esperadas - entidades)
        if inventadas or omitidas:
            return _error("PROFILE_ENTITY_MISMATCH", invented_entities=inventadas, missing_entities=omitidas)

    relaciones = perfil.get("relationships", [])
    if not isinstance(relaciones, list):
        return _error("INVALID_RELATIONSHIPS")

    for index, relacion in enumerate(relaciones):
        if not isinstance(relacion, dict):
            return _error("INVALID_RELATIONSHIP", index=index)

        if not _valid_string(relacion.get("description")):
            return _error("INVALID_RELATIONSHIP_DESCRIPTION", index=index)

        relacionados = relacion.get("related_capabilities")
        if not _valid_string_list(relacionados):
            return _error("INVALID_RELATED_CAPABILITIES", index=index)

        desconocidas = [item for item in relacionados if item not in entidades]
        if desconocidas:
            return _error("UNKNOWN_RELATED_CAPABILITY", index=index, entity_ids=desconocidas)

        if relacion.get("evidence") not in ALLOWED_RELATIONSHIP_EVIDENCE:
            return _error("INVALID_RELATIONSHIP_EVIDENCE", index=index)

        if not _valid_confidence(relacion.get("confidence")):
            return _error("INVALID_RELATIONSHIP_CONFIDENCE", index=index)

    if not _valid_string_list(perfil.get("unknowns", [])):
        return _error("INVALID_UNKNOWNS")

    return {"ok": True, "profile": perfil}


def guardar_perfil_inteligencia(chat_id: str, dispositivo: dict, perfil: dict) -> dict:
    if not chat_id:
        return {"status": "MISSING_CHAT_ID"}
    if not isinstance(dispositivo, dict):
        return {"status": "INVALID_DEVICE"}

    device_id = dispositivo.get("device_id")
    if not device_id:
        return {"status": "MISSING_DEVICE_ID"}
    if dispositivo.get("source_type") != "physical_device":
        return {"status": "UNSUPPORTED_SOURCE_TYPE"}

    validation = validar_perfil_dispositivo(perfil, dispositivo)
    if not validation.get("ok"):
        return {"status": "PROFILE_VALIDATION_ERROR", "validation": validation}

    device_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos_v2").document(str(device_id))
    if not device_ref.get().exists:
        return {"status": "DEVICE_NOT_REGISTERED", "device_id": device_id}

    fingerprint = _fingerprint_metadata(dispositivo)
    generated_at = datetime.now(timezone.utc).isoformat()

    data = {
        "version": INTELLIGENCE_VERSION,
        "status": "validated",
        "generated_by": "device_intelligence",
        "generated_at": generated_at,
        "metadata_fingerprint": fingerprint,
        **perfil,
    }

    device_ref.collection("inteligencia").document("general").set(data)

    return {
        "status": "SUCCESS",
        "device_id": device_id,
        "version": INTELLIGENCE_VERSION,
        "generated_at": generated_at,
        "metadata_fingerprint": fingerprint,
        "capability_count": len(perfil.get("capabilities", [])),
    }


def obtener_perfil_inteligencia(chat_id: str, device_id: str, dispositivo: dict | None = None) -> dict:
    if not chat_id:
        return {"status": "MISSING_CHAT_ID"}
    if not device_id:
        return {"status": "MISSING_DEVICE_ID"}

    ref = (
        db.collection("usuarios")
        .document(str(chat_id))
        .collection("dispositivos_v2")
        .document(str(device_id))
        .collection("inteligencia")
        .document("general")
    )
    doc = ref.get()
    if not doc.exists:
        return {"status": "INTELLIGENCE_NOT_FOUND", "device_id": device_id}

    data = doc.to_dict() or {}
    stale = None
    if dispositivo is not None:
        current_fingerprint = _fingerprint_metadata(dispositivo)
        stale = current_fingerprint != data.get("metadata_fingerprint")

    return {"status": "SUCCESS", "device_id": device_id, "stale": stale, "intelligence": data}


def construir_solicitud_inteligencia(dispositivo: dict) -> dict:
    if not isinstance(dispositivo, dict):
        raise ValueError("dispositivo debe ser un objeto")

    return {
        "task": "ANALYZE_IOT_DEVICE",
        "device": dispositivo,
        "instructions": {
            "infer_semantics": True,
            "infer_roles": True,
            "infer_relationships": True,
            "infer_monitoring_hints": True,
            "preserve_uncertainty": True,
            "include_provenance": True,
            "do_not_invent_entities": True,
            "do_not_generate_code": True,
            "do_not_execute_actions": True,
            "safety_thresholds": (
                "Do not invent safety thresholds. "
                "Mark measurements requiring trusted "
                "external policy knowledge."
            ),
            "relationships": (
                "Do not claim undocumented causal or "
                "internal device relationships. "
                "Distinguish metadata from semantic "
                "inference."
            ),
            "current_values": (
                "Treat current values as snapshots, "
                "not evidence that a value is normal, "
                "abnormal, safe, or dangerous."
            ),
        },
    }

def asegurar_perfil_inteligencia(chat_id: str, entity_id: str, force: bool = False) -> dict:
    """
    Ensures that a registered physical device has a current
    validated semantic intelligence profile.

    Generic flow:
        real HA metadata
        -> check existing intelligence
        -> n8n Device Intelligence when missing/stale
        -> authoritative local validation
        -> Firestore persistence
    """
    if not chat_id:
        return {"status": "MISSING_CHAT_ID"}
    if not entity_id:
        return {"status": "MISSING_ENTITY_ID"}

    # ----------------------------------------------------
    # 1. Build authoritative device metadata
    # ----------------------------------------------------
    metadata_result = obtener_metadata_dispositivo(chat_id, entity_id)
    if metadata_result.get("status") != "SUCCESS":
        return {"status": "METADATA_ERROR", "metadata": metadata_result}

    device = metadata_result.get("device")
    if not isinstance(device, dict):
        return {"status": "INVALID_DEVICE_METADATA"}

    device_id = device.get("device_id")
    if not device_id:
        return {"status": "MISSING_DEVICE_ID"}

    # ----------------------------------------------------
    # 2. Reuse current intelligence whenever possible
    # ----------------------------------------------------
    current = obtener_perfil_inteligencia(chat_id, device_id, dispositivo=device)
    if not force and current.get("status") == "SUCCESS" and current.get("stale") is False:
        return {"status": "ALREADY_CURRENT", "device_id": device_id, "intelligence": current.get("intelligence")}

    reason = (
        "FORCED"
        if force
        else ("STALE" if (current.get("status") == "SUCCESS" and current.get("stale") is True) else "MISSING")
    )

    # ----------------------------------------------------
    # 3. Build constrained LLM request
    # ----------------------------------------------------
    request_payload = construir_solicitud_inteligencia(device)

    # ----------------------------------------------------
    # 4. Call generic Device Intelligence workflow
    # ----------------------------------------------------
    try:
        response = requests.post(DEVICE_INTELLIGENCE_URL, json=request_payload, timeout=(5, 120))
        response.raise_for_status()
        result = response.json()
    except requests.exceptions.Timeout:
        return {"status": "INTELLIGENCE_TIMEOUT", "device_id": device_id, "reason": reason}
    except requests.exceptions.ConnectionError:
        return {"status": "INTELLIGENCE_UNREACHABLE", "device_id": device_id, "reason": reason}
    except requests.exceptions.RequestException as e:
        return {"status": "INTELLIGENCE_REQUEST_ERROR", "device_id": device_id, "reason": reason, "message": str(e)}
    except ValueError:
        return {"status": "INVALID_INTELLIGENCE_RESPONSE", "device_id": device_id, "reason": reason}

    profile = result.get("profile")
    if not isinstance(profile, dict):
        return {"status": "PROFILE_NOT_RETURNED", "device_id": device_id, "reason": reason, "response": result}

    # ----------------------------------------------------
    # 5. AUTHORITATIVE local validation + persistence
    # ----------------------------------------------------
    saved = guardar_perfil_inteligencia(chat_id, device, profile)
    if saved.get("status") != "SUCCESS":
        return {"status": "PROFILE_REJECTED", "device_id": device_id, "reason": reason, "validation": saved}

    return {
        "status": "SUCCESS",
        "device_id": device_id,
        "reason": reason,
        "capability_count": saved.get("capability_count", 0),
        "generated_at": saved.get("generated_at"),
    }
