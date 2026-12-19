import json
from collections import defaultdict, deque
from datetime import datetime, timezone
from services.context import obtener_contexto_hogar
from services.device_intelligence import (obtener_perfil_inteligencia,asegurar_perfil_inteligencia,obtener_metadata_dispositivo,)

_TEMPORAL_HISTORY = defaultdict(lambda: deque(maxlen=240))

_TEMPORAL_WINDOWS_SECONDS = {
    "5m": 5 * 60,
    "10m": 10 * 60,
    "15m": 15 * 60,
    "30m": 30 * 60,
}

def _parse_datetime_utc(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)

def _age_seconds(timestamp, now):
    parsed = _parse_datetime_utc(timestamp)
    if parsed is None:
        return None
    return max(0.0, (now - parsed).total_seconds())

def _numeric(value):
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

def _build_numeric_window(samples, now_ts, window_seconds):
    if len(samples) < 2:
        return None

    start_limit = now_ts - window_seconds
    candidates = [sample for sample in samples if sample["timestamp"] >= start_limit]
    if len(candidates) < 2:
        return None

    first = candidates[0]
    last = candidates[-1]
    first_value = _numeric(first.get("value"))
    last_value = _numeric(last.get("value"))
    if first_value is None or last_value is None:
        return None

    elapsed_seconds = last["timestamp"] - first["timestamp"]
    if elapsed_seconds <= 0:
        return None

    values = [_numeric(sample.get("value")) for sample in candidates]
    values = [value for value in values if value is not None]
    if len(values) < 2:
        return None

    delta = last_value - first_value
    elapsed_minutes = elapsed_seconds / 60.0

    return {
        "sample_count": len(values),
        "elapsed_seconds": round(elapsed_seconds, 1),
        "start_value": first_value,
        "current_value": last_value,
        "delta": round(delta, 4),
        "rate_per_minute": round(delta / elapsed_minutes, 4),
        "minimum": min(values),
        "maximum": max(values),
        "mean": round(sum(values) / len(values), 4),
    }

def _build_temporal_context(chat_id, entity, value, value_type):
    now = datetime.now(timezone.utc)
    now_ts = now.timestamp()
    entity_id = entity.get("entity_id")

    temporal = {
        "observed_at": now.isoformat(),
        "last_changed": entity.get("last_changed"),
        "last_updated": entity.get("last_updated"),
        "state_age_seconds": None,
        "state_age_minutes": None,
        "history_sample_count": 0,
        "numeric_windows": {},
    }

    state_age = _age_seconds(entity.get("last_changed"), now)
    if state_age is not None:
        temporal["state_age_seconds"] = round(state_age, 1)
        temporal["state_age_minutes"] = round(state_age / 60.0, 2)

    if not entity_id or value is None:
        return temporal

    key = (str(chat_id), str(entity_id))
    history = _TEMPORAL_HISTORY[key]

    history.append({"timestamp": now_ts, "value": value})
    temporal["history_sample_count"] = len(history)

    if value_type != "numeric":
        return temporal

    for label, seconds in _TEMPORAL_WINDOWS_SECONDS.items():
        window = _build_numeric_window(history, now_ts, seconds)
        if window is not None:
            temporal["numeric_windows"][label] = window

    return temporal

def _convertir_valor(state, value_type: str):
    if state is None:
        return None
    if state in {"unknown", "unavailable"}:
        return None

    if value_type == "numeric":
        try:
            return float(state)
        except (TypeError, ValueError):
            return None

    if value_type == "boolean":
        if isinstance(state, bool):
            return state
        value = str(state).lower().strip()
        if value == "on":
            return True
        if value == "off":
            return False

    return state

def _construir_observacion(chat_id: str, entity: dict, capability: dict) -> dict:
    available = entity.get("available") is True
    value = None
    if available:
        value = _convertir_valor(entity.get("state"), capability.get("value_type", "unknown"))

    temporal = _build_temporal_context(
        chat_id=chat_id,
        entity=entity,
        value=value,
        value_type=capability.get("value_type", "unknown"),
    )

    return {
        "entity_id": entity.get("entity_id"),
        "semantic_name": capability.get("semantic_name"),
        "value": value,
        "unit": capability.get("unit") or entity.get("unit"),
        "available": available,
        "roles": capability.get("roles", []),
        "monitoring": capability.get("monitoring", {}),
        "safety": capability.get("safety", {}),
        "temporal": temporal,
        "confidence": capability.get("confidence", 0),
    }

def _construir_dispositivo_virtual(chat_id: str, device: dict) -> dict | None:
    """
    Converts useful Home Assistant virtual entities into
    semantic scene observations using platform semantics.

    No entity_id, manufacturer, model or scenario is
    hardcoded here.
    """
    observations = []

    for entity in device.get("entities", []):
        entity_id = entity.get("entity_id")
        domain = entity.get("domain") or (entity_id.split(".", 1)[0] if entity_id and "." in entity_id else None)

        if not entity_id:
            continue

        attributes = entity.get("attributes") or {}

        # HOME ASSISTANT CLIMATE DOMAIN
        if domain == "climate":
            state = entity.get("state")
            available = entity.get("available") is True

            temporal = _build_temporal_context(
                chat_id=chat_id,
                entity=entity,
                value=state,
                value_type="categorical",
            )

            observations.append({
                "entity_id": entity_id,
                "semantic_name": "climate control",
                "value": state,
                "unit": None,
                "available": available,
                "roles": ["comfort", "energy", "appliance operation"],
                "monitoring": {
                    "watch_state_changes": True,
                    "watch_rate_of_change": False,
                    "watch_persistence": True,
                    "watch_baseline_deviation": False,
                },
                "safety": {"semantics": "none", "requires_trusted_policy": False},
                "temporal": temporal,
                "attributes": {
                    "hvac_action": attributes.get("hvac_action"),
                    "current_temperature": attributes.get("current_temperature"),
                    "target_temperature": attributes.get("temperature"),
                    "hvac_modes": attributes.get("hvac_modes"),
                },
                "confidence": 1.0,
            })

    if not observations:
        return None

    return {
        "device_id": device.get("device_id"),
        "device_name": device.get("nombre"),
        "manufacturer": device.get("fabricante"),
        "model": device.get("modelo"),
        "device_summary": "Home Assistant virtual entity represented using verified platform semantics.",
        "observations": observations,
    }

def construir_escena_semantica(chat_id: str) -> dict:
    raw_result = obtener_contexto_hogar(chat_id)
    raw = json.loads(raw_result) if isinstance(raw_result, str) else raw_result

    if raw.get("status") != "SUCCESS":
        return raw

    areas = {}
    unassigned = []
    skipped = []
    learned_count = 0

    for device in raw.get("devices", []):
        source_type = device.get("source_type")

        # VIRTUAL HOME ASSISTANT ENTITIES
        if source_type == "virtual_entity":
            virtual_scene = _construir_dispositivo_virtual(chat_id, device)
            if virtual_scene is None:
                continue

            area_id = device.get("area_id")
            area_name = device.get("area_name")

            if not (area_id or area_name):
                unassigned.append(virtual_scene)
                continue

            key = area_id or area_name
            if key not in areas:
                areas[key] = {"area_id": area_id, "area_name": area_name, "devices": []}

            areas[key]["devices"].append(virtual_scene)

            continue

        # LEARNED PHYSICAL DEVICES
        if source_type != "physical_device":
            continue

        device_id = device.get("device_id")
        if not device_id:
            continue

        entity_for_learning = next(
            (entity.get("entity_id") for entity in device.get("entities", []) if entity.get("entity_id")),
            None,
        )

        if not entity_for_learning:
            skipped.append({
                "device_id": device_id,
                "device_name": device.get("nombre"),
                "reason": "NO_ENTITY_FOR_INTELLIGENCE",
            })
            continue

        metadata_result = obtener_metadata_dispositivo(chat_id, entity_for_learning)

        if metadata_result.get("status") != "SUCCESS":
            skipped.append({
                "device_id": device_id,
                "device_name": device.get("nombre"),
                "reason": "INTELLIGENCE_METADATA_ERROR",
                "metadata_result": metadata_result,
            })
            continue

        canonical_device = metadata_result.get("device")
        if not isinstance(canonical_device, dict):
            skipped.append({
                "device_id": device_id,
                "device_name": device.get("nombre"),
                "reason": "INVALID_INTELLIGENCE_METADATA",
            })
            continue

        intelligence_result = obtener_perfil_inteligencia(chat_id, device_id, dispositivo=canonical_device)
        intelligence_status = intelligence_result.get("status")
        intelligence_stale = intelligence_result.get("stale") if (intelligence_status == "SUCCESS") else None
        needs_intelligence = intelligence_status != "SUCCESS" or intelligence_stale is True

        healing_result = None

        if needs_intelligence:
            try:
                healing_result = asegurar_perfil_inteligencia(chat_id=chat_id, entity_id=entity_for_learning)
            except Exception as e:
                healing_result = {"status": "SELF_HEAL_ERROR", "message": str(e)}

            if isinstance(healing_result, dict) and healing_result.get("status") in {"SUCCESS", "ALREADY_CURRENT"}:

                metadata_result = obtener_metadata_dispositivo(chat_id, entity_for_learning)

                if metadata_result.get("status") == "SUCCESS" and isinstance(metadata_result.get("device"), dict):
                    canonical_device = metadata_result["device"]

                intelligence_result = obtener_perfil_inteligencia(chat_id, device_id, dispositivo=canonical_device)

        if intelligence_result.get("status") != "SUCCESS" or intelligence_result.get("stale") is True:
            skipped.append({
                "device_id": device_id,
                "device_name": device.get("nombre"),
                "reason": intelligence_result.get("status"),
                "stale": intelligence_result.get("stale"),
                "self_healing": healing_result,
            })
            continue

        intelligence = intelligence_result.get("intelligence", {})
        capability_map = {
            capability.get("entity_id"): capability
            for capability in intelligence.get("capabilities", [])
            if capability.get("entity_id")
        }

        observations = []
        for entity in device.get("entities", []):
            capability = capability_map.get(entity.get("entity_id"))
            if not capability:
                continue
            observations.append(_construir_observacion(chat_id, entity, capability))

        if not observations:
            continue

        learned_count += 1

        device_scene = {
            "device_id": device_id,
            "device_name": device.get("nombre"),
            "manufacturer": device.get("fabricante"),
            "model": device.get("modelo"),
            "device_summary": intelligence.get("device_summary"),
            "observations": observations,
        }

        area_id = device.get("area_id")
        area_name = device.get("area_name")

        if not (area_id or area_name):
            unassigned.append(device_scene)
            continue

        key = area_id or area_name
        if key not in areas:
            areas[key] = {"area_id": area_id, "area_name": area_name, "devices": []}

        areas[key]["devices"].append(device_scene)

    return {
        "status": "SUCCESS",
        "learned_device_count": learned_count,
        "areas": list(areas.values()),
        "unassigned": unassigned,
        "skipped_devices": skipped,
    }

def _indexar_observaciones(scene: dict) -> dict:
    index = {}

    def add_device(device: dict, area: dict | None):
        for obs in device.get("observations", []):
            entity_id = obs.get("entity_id")
            if not entity_id:
                continue
            index[entity_id] = {**obs, "device_name": device.get("device_name"), "area": area}

    for area in scene.get("areas", []):
        area_info = {"id": area.get("area_id"), "name": area.get("area_name")}
        for device in area.get("devices", []):
            add_device(device, area_info)

    for device in scene.get("unassigned", []):
        add_device(device, None)

    return index

def extraer_consultas_politica_verificadas(scene: dict, analysis: dict) -> dict:
    if analysis.get("decision") != "POLICY_REQUIRED":
        return {"status": "NOT_REQUIRED", "queries": [], "rejected": []}

    index = _indexar_observaciones(scene)
    queries = []
    rejected = []
    seen = set()

    for proposed in analysis.get("policy_queries", []):
        entity_id = proposed.get("entity_id")

        if not entity_id:
            rejected.append({"entity_id": None, "reason": "MISSING_ENTITY_ID"})
            continue
        if entity_id in seen:
            continue
        seen.add(entity_id)

        observation = index.get(entity_id)
        if not observation:
            rejected.append({"entity_id": entity_id, "reason": "ENTITY_NOT_IN_SCENE"})
            continue

        if observation.get("available") is not True:
            rejected.append({"entity_id": entity_id, "reason": "OBSERVATION_UNAVAILABLE"})
            continue

        if observation.get("value") is None:
            rejected.append({"entity_id": entity_id, "reason": "MISSING_VALUE"})
            continue

        safety = observation.get("safety", {})
        if safety.get("requires_trusted_policy") is not True:
            rejected.append({"entity_id": entity_id, "reason": "POLICY_NOT_REQUIRED_BY_PROFILE"})
            continue

        queries.append({
            "entity_id": entity_id,
            "semantic_name": observation.get("semantic_name"),
            "value": observation.get("value"),
            "unit": observation.get("unit"),
        })

    return {"status": "SUCCESS", "query_count": len(queries), "queries": queries, "rejected": rejected}

def extraer_observaciones_razonamiento_verificadas(scene: dict, analysis: dict) -> dict:
    if analysis.get("decision") != "REASON":
        return {"status": "NOT_REQUIRED", "observation_count": 0, "observations": [], "rejected": []}

    index = _indexar_observaciones(scene)
    observations = []
    rejected = []
    seen = set()

    proposed_observations = analysis.get("observations", [])
    if not isinstance(proposed_observations, list):
        return {
            "status": "INVALID_ANALYSIS",
            "observation_count": 0,
            "observations": [],
            "rejected": [{"entity_id": None, "reason": "INVALID_OBSERVATIONS"}],
        }

    for proposed in proposed_observations:
        if not isinstance(proposed, dict):
            rejected.append({"entity_id": None, "reason": "INVALID_OBSERVATION"})
            continue

        entity_id = proposed.get("entity_id")
        if not entity_id:
            rejected.append({"entity_id": None, "reason": "MISSING_ENTITY_ID"})
            continue
        if entity_id in seen:
            continue
        seen.add(entity_id)

        observation = index.get(entity_id)
        if not observation:
            rejected.append({"entity_id": entity_id, "reason": "ENTITY_NOT_IN_SCENE"})
            continue

        if observation.get("available") is not True:
            rejected.append({"entity_id": entity_id, "reason": "OBSERVATION_UNAVAILABLE"})
            continue

        if observation.get("value") is None:
            rejected.append({"entity_id": entity_id, "reason": "MISSING_VALUE"})
            continue

        safety = observation.get("safety", {})

        if safety.get("semantics") == "explicit_alarm":
            rejected.append({"entity_id": entity_id, "reason": "EXPLICIT_ALARM_RESERVED_FOR_FAST_LANE"})
            continue

        if safety.get("requires_trusted_policy") is True:
            rejected.append({"entity_id": entity_id, "reason": "TRUSTED_POLICY_REQUIRED"})
            continue

        observations.append({
            "entity_id": entity_id,
            "semantic_name": observation.get("semantic_name"),
            "value": observation.get("value"),
            "unit": observation.get("unit"),
            "device_name": observation.get("device_name"),
            "area": observation.get("area"),
            "roles": observation.get("roles", []),
            "monitoring": observation.get("monitoring", {}),
            "safety": safety,
            "temporal": observation.get("temporal", {}),
            "confidence": observation.get("confidence", 0),
        })

    return {
        "status": "SUCCESS",
        "observation_count": len(observations),
        "observations": observations,
        "rejected": rejected,
    }
