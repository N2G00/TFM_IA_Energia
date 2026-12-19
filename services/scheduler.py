import json
import uuid

import requests
from google.cloud import firestore
from datetime import datetime, timedelta, timezone
from google.cloud import firestore
from app_config import db, SCHEDULE_ACTION_URL

class _TimingError(Exception):
    def __init__(self, payload: dict):
        self.payload = payload


def _resolver_timing(action_timing: str, now: datetime) -> str:
    """
    Returns "now" or a resolved ISO-8601 UTC timestamp. Raises
    _TimingError(payload) with a ready-to-return error dict on
    anything invalid.
    """
    raw_timing = str(action_timing or "").strip()
    if raw_timing.lower() == "now":
        return "now"

    try:
        parsed = datetime.fromisoformat(raw_timing.replace("Z", "+00:00"))
    except ValueError:
        raise _TimingError({"status": "INVALID_ACTION_TIMING"})

    if parsed.tzinfo is None:
        raise _TimingError({
            "status": "TIMEZONE_REQUIRED",
            "message": "action_timing debe incluir zona horaria.",
        })

    parsed = parsed.astimezone(timezone.utc)

    return "now" if parsed <= now else parsed.isoformat()


def proponer_accion_hogar(
    chat_id: str,
    entity_id: str,
    accion: str,
    action_timing: str,
    proposal_message: str,
    parametros: dict | None = None,
    motivo: str | None = None,
) -> str:
    """
    Proposes a device action to the user for explicit yes/no
    confirmation over Telegram, instead of scheduling it directly.

    action_timing must be either the literal string "now" (execute as
    soon as the user confirms) or an absolute ISO-8601 timestamp with
    timezone (schedule it for that future moment if confirmed, via
    programar_accion_ha, rather than executing immediately). Choosing
    "now" for something that should really happen later - or vice
    versa - is a caller mistake this function cannot detect.
    """
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not entity_id:
        return json.dumps({"status": "MISSING_ENTITY_ID"})
    if not accion:
        return json.dumps({"status": "MISSING_ACTION"})
    if not proposal_message:
        return json.dumps({"status": "MISSING_PROPOSAL_MESSAGE"})

    now = datetime.now(timezone.utc)
    try:
        resolved_timing = _resolver_timing(action_timing, now)
    except _TimingError as e:
        return json.dumps(e.payload, ensure_ascii=False)

    schedule_id = str(uuid.uuid4())
    schedule_ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)

    schedule_data = {
        "schedule_id": schedule_id,
        "task_type": "proposed_ha_action",
        "status": "awaiting_confirmation",
        "proposed_action": {
            "entity_id": entity_id,
            "action": accion,
            "parameters": parametros or {},
        },
        "action_timing": resolved_timing,
        "proposal_message": proposal_message,
        "reason": motivo,
        "created_at": now.isoformat(),
        "source": "mcp_scheduler",
    }

    try:
        schedule_ref.set(schedule_data)
    except Exception as e:
        return json.dumps({"status": "PERSISTENCE_ERROR", "message": str(e)}, ensure_ascii=False)

    return json.dumps(
        {"status": "PROPOSED", "schedule_id": schedule_id, "action_timing": resolved_timing},
        ensure_ascii=False,
    )


def proponer_plan_hogar(chat_id: str, plan_message: str, steps: list, motivo: str | None = None) -> str:
    """
    Like proponer_accion_hogar, but for a coherent multi-step plan
    (e.g. "turn the AC on now, off in 30 minutes, on again later")
    presented as ONE message with ONE yes/no confirmation, rather than
    one confirmation per step.

    steps must be a non-empty list of objects, each shaped like:
    {"step_timing": "now"|<ISO-8601 with timezone>, "entity_id": "...",
     "action": "...", "parameters": {...}}

    plan_message must already contain the full human-readable
    explanation of the plan and its reasoning (including any concrete
    savings figure, if one could be honestly computed from real price
    and consumption data) - it is sent to the user exactly as given.
    """
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not plan_message:
        return json.dumps({"status": "MISSING_PLAN_MESSAGE"})
    if not isinstance(steps, list) or not steps:
        return json.dumps({"status": "MISSING_STEPS"})

    now = datetime.now(timezone.utc)
    resolved_steps = []

    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            return json.dumps({"status": "INVALID_STEP", "index": index})

        entity_id = step.get("entity_id")
        accion = step.get("action")
        if not entity_id:
            return json.dumps({"status": "STEP_MISSING_ENTITY_ID", "index": index})
        if not accion:
            return json.dumps({"status": "STEP_MISSING_ACTION", "index": index})

        try:
            resolved_timing = _resolver_timing(step.get("step_timing"), now)
        except _TimingError as e:
            return json.dumps({**e.payload, "index": index}, ensure_ascii=False)

        resolved_steps.append({
            "step_timing": resolved_timing,
            "entity_id": entity_id,
            "action": accion,
            "parameters": step.get("parameters") or {},
        })

    schedule_id = str(uuid.uuid4())
    schedule_ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)

    schedule_data = {
        "schedule_id": schedule_id,
        "task_type": "proposed_plan_action",
        "status": "awaiting_confirmation",
        "proposed_plan": resolved_steps,
        "proposal_message": plan_message,
        "reason": motivo,
        "created_at": now.isoformat(),
        "source": "mcp_scheduler",
    }

    try:
        schedule_ref.set(schedule_data)
    except Exception as e:
        return json.dumps({"status": "PERSISTENCE_ERROR", "message": str(e)}, ensure_ascii=False)

    return json.dumps(
        {"status": "PROPOSED", "schedule_id": schedule_id, "step_count": len(resolved_steps)},
        ensure_ascii=False,
    )


def programar_accion_ha(
    chat_id: str,
    entity_id: str,
    accion: str,
    timing_type: str,
    parametros: dict | None = None,
    delay_minutes: float | None = None,
    execute_at: str | None = None,
) -> str:
    if not SCHEDULE_ACTION_URL:
        return json.dumps(
            {"status": "CONFIG_ERROR", "message": "Falta SCHEDULE_ACTION_URL."},
            ensure_ascii=False,
        )
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not entity_id:
        return json.dumps({"status": "MISSING_ENTITY_ID"})
    if not accion:
        return json.dumps({"status": "MISSING_ACTION"})

    timing_type = str(timing_type).lower().strip()
    now = datetime.now(timezone.utc)
    requested_timing = {"type": timing_type}

    if timing_type == "delay":
        try:
            delay_minutes = float(delay_minutes)
            if delay_minutes < 0:
                raise ValueError
        except (TypeError, ValueError):
            return json.dumps({"status": "INVALID_DELAY"})

        requested_timing["minutes"] = delay_minutes
        execute_dt = now + timedelta(minutes=delay_minutes)

    elif timing_type == "absolute":
        if not execute_at:
            return json.dumps({"status": "MISSING_EXECUTE_AT"})

        raw_execute_at = str(execute_at).strip()
        try:
            execute_dt = datetime.fromisoformat(raw_execute_at.replace("Z", "+00:00"))
        except ValueError:
            return json.dumps({"status": "INVALID_EXECUTE_AT"})

        if execute_dt.tzinfo is None:
            return json.dumps(
                {"status": "TIMEZONE_REQUIRED", "message": "execute_at debe incluir zona horaria."},
                ensure_ascii=False,
            )

        execute_dt = execute_dt.astimezone(timezone.utc)
        if execute_dt <= now:
            return json.dumps({"status": "EXECUTE_AT_IN_PAST"})

        requested_timing["execute_at"] = raw_execute_at

    else:
        return json.dumps({"status": "INVALID_TIMING_TYPE", "supported": ["delay", "absolute"]})

    resolved_execute_at = execute_dt.isoformat()
    schedule_id = str(uuid.uuid4())
    parameters = parametros or {}

    schedule_ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)

    schedule_data = {
        "schedule_id": schedule_id,
        "entity_id": entity_id,
        "action": accion,
        "parameters": parameters,
        "requested_timing": requested_timing,
        "execute_at": resolved_execute_at,
        "created_at": now.isoformat(),
        "status": "pending",
        "source": "mcp_scheduler",
    }

    try:
        schedule_ref.set(schedule_data)
    except Exception as e:
        return json.dumps({"status": "PERSISTENCE_ERROR", "message": str(e)}, ensure_ascii=False)

    scheduler_timing = {"type": "absolute", "execute_at": resolved_execute_at}
    payload = {
        "schedule_id": schedule_id,
        "chat_id": str(chat_id),
        "action": {"entity_id": entity_id, "action": accion, "parameters": parameters},
        "timing": scheduler_timing,
    }

    try:
        response = requests.post(SCHEDULE_ACTION_URL, json=payload, timeout=5)

        if response.status_code not in (200, 201):
            schedule_ref.set(
                {"status": "failed", "error": "SCHEDULER_ERROR", "http_status": response.status_code},
                merge=True,
            )
            return json.dumps(
                {
                    "status": "SCHEDULER_ERROR",
                    "schedule_id": schedule_id,
                    "http_status": response.status_code,
                    "details": response.text[:500],
                },
                ensure_ascii=False,
            )

        schedule_ref.set(
            {"status": "scheduled", "scheduled_at": datetime.now(timezone.utc).isoformat()},
            merge=True,
        )

        return json.dumps(
            {
                "status": "SCHEDULED",
                "schedule_id": schedule_id,
                "entity_id": entity_id,
                "action": accion,
                "parameters": parameters,
                "execute_at": resolved_execute_at,
                "requested_timing": requested_timing,
            },
            ensure_ascii=False,
            indent=2,
        )

    except requests.exceptions.Timeout:
        schedule_ref.set({"status": "scheduler_unknown", "error": "SCHEDULER_TIMEOUT"}, merge=True)
        return json.dumps({"status": "SCHEDULER_TIMEOUT", "schedule_id": schedule_id})

    except requests.exceptions.ConnectionError:
        schedule_ref.set({"status": "failed", "error": "SCHEDULER_UNREACHABLE"}, merge=True)
        return json.dumps({"status": "SCHEDULER_UNREACHABLE", "schedule_id": schedule_id})

    except Exception as e:
        schedule_ref.set({"status": "failed", "error": str(e)}, merge=True)
        return json.dumps(
            {"status": "ERROR", "schedule_id": schedule_id, "message": str(e)},
            ensure_ascii=False,
        )

def programar_tarea_futura(
    chat_id: str,
    task_type: str,
    payload: dict,
    timing_type: str,
    delay_minutes: float | None = None,
    execute_at: str | None = None,
) -> str:
    if not SCHEDULE_ACTION_URL:
        return json.dumps(
            {"status": "CONFIG_ERROR", "message": "Falta SCHEDULE_ACTION_URL."},
            ensure_ascii=False,
        )
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})

    task_type = str(task_type).lower().strip()
    supported_task_types = {"observation", "contextual_reasoning", "profile_update"}
    if task_type not in supported_task_types:
        return json.dumps({"status": "INVALID_TASK_TYPE", "supported": sorted(supported_task_types)})

    if not isinstance(payload, dict):
        return json.dumps({"status": "INVALID_PAYLOAD"})

    if task_type == "observation":
        capability = payload.get("capability")
        if not capability:
            return json.dumps({"status": "MISSING_CAPABILITY"})

    if task_type == "profile_update":
        fields = payload.get("fields")
        if not isinstance(fields, dict) or not fields:
            return json.dumps({"status": "MISSING_FIELDS"})

    timing_type = str(timing_type).lower().strip()
    now = datetime.now(timezone.utc)
    requested_timing = {"type": timing_type}

    if timing_type == "delay":
        try:
            delay_minutes = float(delay_minutes)
            if delay_minutes < 0:
                raise ValueError
        except (TypeError, ValueError):
            return json.dumps({"status": "INVALID_DELAY"})

        requested_timing["minutes"] = delay_minutes
        execute_dt = now + timedelta(minutes=delay_minutes)

    elif timing_type == "absolute":
        if not execute_at:
            return json.dumps({"status": "MISSING_EXECUTE_AT"})

        raw_execute_at = str(execute_at).strip()
        try:
            execute_dt = datetime.fromisoformat(raw_execute_at.replace("Z", "+00:00"))
        except ValueError:
            return json.dumps({"status": "INVALID_EXECUTE_AT"})

        if execute_dt.tzinfo is None:
            return json.dumps(
                {"status": "TIMEZONE_REQUIRED", "message": "execute_at debe incluir zona horaria."},
                ensure_ascii=False,
            )

        execute_dt = execute_dt.astimezone(timezone.utc)
        if execute_dt <= now:
            return json.dumps({"status": "EXECUTE_AT_IN_PAST"})

        requested_timing["execute_at"] = raw_execute_at

    else:
        return json.dumps({"status": "INVALID_TIMING_TYPE", "supported": ["delay", "absolute"]})

    schedule_id = str(uuid.uuid4())
    resolved_execute_at = execute_dt.isoformat()

    schedule_ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)

    schedule_data = {
        "schedule_id": schedule_id,
        "task_type": task_type,
        "payload": payload,
        "requested_timing": requested_timing,
        "execute_at": resolved_execute_at,
        "created_at": now.isoformat(),
        "status": "pending",
        "source": "mcp_scheduler",
    }

    try:
        schedule_ref.set(schedule_data)
    except Exception as e:
        return json.dumps({"status": "PERSISTENCE_ERROR", "message": str(e)}, ensure_ascii=False)

    request_payload = {
        "schedule_id": schedule_id,
        "chat_id": str(chat_id),
        "task_type": task_type,
        "payload": payload,
        "timing": {"type": "absolute", "execute_at": resolved_execute_at},
    }

    try:
        response = requests.post(SCHEDULE_ACTION_URL, json=request_payload, timeout=5)

        if response.status_code not in (200, 201):
            schedule_ref.set(
                {"status": "failed", "error": "SCHEDULER_ERROR", "http_status": response.status_code},
                merge=True,
            )
            return json.dumps(
                {
                    "status": "SCHEDULER_ERROR",
                    "schedule_id": schedule_id,
                    "http_status": response.status_code,
                    "details": response.text[:500],
                },
                ensure_ascii=False,
            )

        schedule_ref.set(
            {"status": "scheduled", "scheduled_at": datetime.now(timezone.utc).isoformat()},
            merge=True,
        )

        return json.dumps(
            {
                "status": "SCHEDULED",
                "schedule_id": schedule_id,
                "task_type": task_type,
                "payload": payload,
                "execute_at": resolved_execute_at,
                "requested_timing": requested_timing,
            },
            ensure_ascii=False,
            indent=2,
        )

    except requests.exceptions.Timeout:
        schedule_ref.set({"status": "scheduler_unknown", "error": "SCHEDULER_TIMEOUT"}, merge=True)
        return json.dumps({"status": "SCHEDULER_TIMEOUT", "schedule_id": schedule_id})

    except requests.exceptions.ConnectionError:
        schedule_ref.set({"status": "failed", "error": "SCHEDULER_UNREACHABLE"}, merge=True)
        return json.dumps({"status": "SCHEDULER_UNREACHABLE", "schedule_id": schedule_id})

    except Exception as e:
        schedule_ref.set({"status": "failed", "error": str(e)}, merge=True)
        return json.dumps(
            {"status": "ERROR", "schedule_id": schedule_id, "message": str(e)},
            ensure_ascii=False,
        )

def actualizar_estado_tarea_programada(
    chat_id: str,
    schedule_id: str,
    status: str,
    result: dict | None = None,
    error: str | None = None,
) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not schedule_id:
        return json.dumps({"status": "MISSING_SCHEDULE_ID"})

    allowed_statuses = {"scheduled", "executing", "awaiting_confirmation", "completed", "cancelled", "failed"}
    status = str(status).lower().strip()
    if status not in allowed_statuses:
        return json.dumps({"status": "INVALID_STATUS", "allowed": sorted(allowed_statuses)})

    try:
        ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)
        doc = ref.get()
        if not doc.exists:
            return json.dumps({"status": "SCHEDULE_NOT_FOUND"})

        update = {"status": status, "updated_at": datetime.now(timezone.utc).isoformat()}
        if result is not None:
            update["result"] = result
        if error is not None:
            update["error"] = error
        if status == "completed":
            update["completed_at"] = datetime.now(timezone.utc).isoformat()

        ref.set(update, merge=True)

        return json.dumps(
            {"status": "SUCCESS", "schedule_id": schedule_id, "task_status": status},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

def obtener_tarea_programada(chat_id: str, schedule_id: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not schedule_id:
        return json.dumps({"status": "MISSING_SCHEDULE_ID"})

    try:
        ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)
        doc = ref.get()
        if not doc.exists:
            return json.dumps({"status": "SCHEDULE_NOT_FOUND"})

        data = doc.to_dict()
        return json.dumps({"status": "SUCCESS", "task": data}, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

def cancelar_tarea_programada(chat_id: str, schedule_id: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not schedule_id:
        return json.dumps({"status": "MISSING_SCHEDULE_ID"})

    try:
        ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)
        doc = ref.get()
        if not doc.exists:
            return json.dumps({"status": "SCHEDULE_NOT_FOUND"})

        data = doc.to_dict()
        current_status = data.get("status")
        if current_status == "cancelled":
            return json.dumps({"status": "ALREADY_CANCELLED", "schedule_id": schedule_id})
        if current_status == "completed":
            return json.dumps({"status": "ALREADY_COMPLETED", "schedule_id": schedule_id})

        ref.set(
            {
                "status": "cancelled",
                "cancelled_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
            merge=True,
        )

        return json.dumps(
            {"status": "SUCCESS", "schedule_id": schedule_id, "task_status": "cancelled"},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

def listar_tareas_programadas(chat_id: str, solo_pendientes: bool = True) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})

    try:
        ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas")
        tasks = []

        for doc in ref.stream():
            data = doc.to_dict()
            status = data.get("status")
            if solo_pendientes and status not in {"pending", "scheduled", "scheduler_unknown"}:
                continue

            task_type = data.get("task_type")
            if not task_type:
                if data.get("entity_id"):
                    task_type = "ha_action"

            tasks.append({
                "schedule_id": data.get("schedule_id", doc.id),
                "task_type": task_type,
                "status": status,
                "execute_at": data.get("execute_at"),
                "payload": data.get("payload"),
                "entity_id": data.get("entity_id"),
                "action": data.get("action"),
                "parameters": data.get("parameters"),
            })

        tasks.sort(key=lambda item: item.get("execute_at") or "")

        return json.dumps(
            {"status": "SUCCESS", "count": len(tasks), "tasks": tasks},
            ensure_ascii=False,
            indent=2,
        )
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

def reclamar_tarea_programada(chat_id: str, schedule_id: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not schedule_id:
        return json.dumps({"status": "MISSING_SCHEDULE_ID"})

    try:
        ref = db.collection("usuarios").document(str(chat_id)).collection("acciones_programadas").document(schedule_id)
        transaction = db.transaction()

        @firestore.transactional
        def claim(transaction, ref):
            snapshot = ref.get(transaction=transaction)
            if not snapshot.exists:
                return {"status": "SCHEDULE_NOT_FOUND", "allowed": False}

            data = snapshot.to_dict()
            current_status = data.get("status")
            executable_statuses = {"pending", "scheduled", "scheduler_unknown"}
            if current_status not in executable_statuses:
                return {"status": "EXECUTION_BLOCKED", "allowed": False, "task_status": current_status}

            now = datetime.now(timezone.utc).isoformat()
            transaction.update(ref, {"status": "executing", "execution_started_at": now, "updated_at": now})

            return {"status": "EXECUTION_ALLOWED", "allowed": True, "task_status": "executing"}

        result = claim(transaction, ref)
        result["schedule_id"] = schedule_id

        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({"status": "ERROR", "allowed": False, "message": str(e)}, ensure_ascii=False)
