import threading
import time

_STATE = {}
_LOCK = threading.Lock()

DEFAULT_RECHECK_SECONDS = 900
DEFAULT_NUMERIC_RELATIVE_TRIGGER = 0.10

def _is_numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)
#calcule le pourcentage de variation , elle est appellee par evaluar_disparo_escena
def _relative_change(previous, current):
    denominator = max(abs(float(previous)), abs(float(current)), 1.0)
    return abs(float(current) - float(previous)) / denominator

def _eligible_observation(observation: dict) -> bool:
    safety = observation.get("safety") or {}
#celle si n a pas besoin de Scene sentinel, car cest une alarme, elle a sa fast lane
    if safety.get("semantics") == "explicit_alarm":
        return False

    monitoring = observation.get("monitoring") or {}
    return (
        any(
            monitoring.get(field) is True
            for field in ("watch_state_changes", "watch_rate_of_change", "watch_persistence", "watch_baseline_deviation")
        )
        or safety.get("requires_trusted_policy") is True
    )

def _flatten_scene(scene: dict) -> dict:
    result = {}

    def add_device(device: dict, area: dict | None):
        for observation in device.get("observations", []):
            if not _eligible_observation(observation):
                continue

            entity_id = observation.get("entity_id")
            if not entity_id:
                continue

            result[entity_id] = {
                "value": observation.get("value"),
                "available": observation.get("available"),
                "semantic_name": observation.get("semantic_name"),
                "monitoring": observation.get("monitoring") or {},
                "safety": observation.get("safety") or {},
                "area": area,
            }

    for area in scene.get("areas", []):
        area_info = {"id": area.get("area_id"), "name": area.get("area_name")}
        for device in area.get("devices", []):
            add_device(device, area_info)

    for device in scene.get("unassigned", []):
        add_device(device, None)

    return result

def _needs_periodic_recheck(snapshot: dict) -> bool:
    for observation in snapshot.values():
        monitoring = observation.get("monitoring") or {}
        safety = observation.get("safety") or {}
        if (
            monitoring.get("watch_persistence") is True
            or monitoring.get("watch_baseline_deviation") is True
            or safety.get("requires_trusted_policy") is True
        ):
            return True

    return False

def evaluar_disparo_escena(
    chat_id: str,
    scene: dict,
    recheck_seconds: float = DEFAULT_RECHECK_SECONDS,
    numeric_relative_trigger: float = DEFAULT_NUMERIC_RELATIVE_TRIGGER,
    force: bool = False,
) -> dict:
    key = str(chat_id)
    now = time.monotonic()
    current = _flatten_scene(scene)

    with _LOCK:
        state = _STATE.setdefault(key, {"snapshot": None, "last_trigger": 0.0})
        previous = state["snapshot"]
        reasons = []

        if force:
            reasons.append("forced")
        elif previous is None:
            if current:
                reasons.append("initial_semantic_scan")
        else:
            previous_ids = set(previous)
            current_ids = set(current)

            if previous_ids != current_ids:
                reasons.append("entity_set_change")

            for entity_id in previous_ids & current_ids:
                before = previous[entity_id]
                after = current[entity_id]

                if before.get("available") != after.get("available"):
                    reasons.append("availability_change:" + entity_id)
                    continue

                if after.get("available") is not True:
                    continue

                previous_value = before.get("value")
                current_value = after.get("value")
                if previous_value == current_value:
                    continue

                monitoring = after.get("monitoring") or {}

                if _is_numeric(previous_value) and _is_numeric(current_value):
                    safety = after.get("safety") or {}
                    numeric_watch = (
                        monitoring.get("watch_rate_of_change") is True
                        or monitoring.get("watch_state_changes") is True
                        or safety.get("requires_trusted_policy") is True
                    )
                    if numeric_watch and _relative_change(previous_value, current_value) >= numeric_relative_trigger:
                        reasons.append("numeric_change:" + entity_id)

                elif monitoring.get("watch_state_changes") is True:
                    reasons.append("state_change:" + entity_id)

            seconds_since_trigger = (
                now - state["last_trigger"] if state["last_trigger"] else float("inf")
            )

            if not reasons and seconds_since_trigger >= recheck_seconds and _needs_periodic_recheck(current):
                reasons.append("periodic_semantic_recheck")

        state["snapshot"] = current
        if reasons:
            state["last_trigger"] = now

    if not reasons:
        return {"status": "NO_TRIGGER", "observation_count": len(current)}

    return {"status": "TRIGGER", "reasons": reasons, "observation_count": len(current)}
