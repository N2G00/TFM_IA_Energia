import json
import threading
import time
import uuid
from datetime import datetime, timezone
import requests
from app_config import MEASUREMENT_COMPLETED_URL, db
from services.electricity import obtener_precio_para_instante
from services.home_assistant import _obtener_credenciales_ha

def iniciar_medicion_consumo(
    chat_id: str,
    power_entity_id: str,
    nombre_tarea: str = "Medición de consumo",
    modo: str | None = None,
    start_threshold_w: float = 5.0,
    finish_threshold_w: float = 3.0,
    finish_persistence_minutes: float = 5.0,
) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not power_entity_id or "." not in power_entity_id:
        return json.dumps({"status": "INVALID_ENTITY_ID"})

    try:
        start_threshold_w = float(start_threshold_w)
        finish_threshold_w = float(finish_threshold_w)
        finish_persistence_minutes = float(finish_persistence_minutes)
    except (TypeError, ValueError):
        return json.dumps({"status": "INVALID_THRESHOLDS"})

    if start_threshold_w <= finish_threshold_w or finish_threshold_w < 0 or finish_persistence_minutes <= 0:
        return json.dumps(
            {
                "status": "INVALID_THRESHOLDS",
                "message": "start_threshold_w debe ser mayor que finish_threshold_w.",
            },
            ensure_ascii=False,
        )

    try:
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({"status": error})

        headers = {
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json",
        }
        response = requests.get(f"{ha_url}/api/states/{power_entity_id}", headers=headers, timeout=5)

        if response.status_code in (401, 403):
            return json.dumps({"status": "HA_AUTH_ERROR"})
        if response.status_code == 404:
            return json.dumps({"status": "ENTITY_NOT_FOUND", "entity_id": power_entity_id})
        if response.status_code != 200:
            return json.dumps({"status": "HA_HTTP_ERROR", "http_status": response.status_code})

        state = response.json()
        raw_value = state.get("state")
        attrs = state.get("attributes", {})

        if raw_value in {"unknown", "unavailable", None}:
            return json.dumps({"status": "POWER_SENSOR_UNAVAILABLE", "entity_id": power_entity_id})

        try:
            power_value = float(raw_value)
        except (TypeError, ValueError):
            return json.dumps({"status": "INVALID_POWER_VALUE", "value": raw_value})

        unit = attrs.get("unit_of_measurement")
        device_class = attrs.get("device_class")

        if device_class != "power" and unit not in {"W", "kW"}:
            return json.dumps(
                {
                    "status": "NOT_POWER_SENSOR",
                    "entity_id": power_entity_id,
                    "device_class": device_class,
                    "unit": unit,
                },
                ensure_ascii=False,
            )

        if unit == "kW":
            power_w = power_value * 1000.0
        else:
            power_w = power_value

        measurements_ref = db.collection("usuarios").document(str(chat_id)).collection("mediciones_consumo")

        for existing_doc in measurements_ref.stream():
            existing = existing_doc.to_dict()
            if existing.get("power_entity_id") == power_entity_id and existing.get("status") in {"waiting_for_start", "active"}:
                return json.dumps(
                    {
                        "status": "ALREADY_MEASURING",
                        "measurement_id": existing.get("measurement_id", existing_doc.id),
                        "measurement_status": existing.get("status"),
                    },
                    ensure_ascii=False,
                )

        measurement_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat()

        if power_w >= start_threshold_w:
            measurement_status = "active"
            active_started_at = now_iso
            peak_power_w = power_w
        else:
            measurement_status = "waiting_for_start"
            active_started_at = None
            peak_power_w = 0.0

        measurement_data = {
            "measurement_id": measurement_id,
            "chat_id": str(chat_id),
            "power_entity_id": power_entity_id,
            "power_entity_name": attrs.get("friendly_name", power_entity_id),
            "nombre_tarea": nombre_tarea,
            "modo": modo,
            "status": measurement_status,
            "created_at": now_iso,
            "active_started_at": active_started_at,
            "finished_at": None,
            "last_sample_at": now_iso,
            "last_power_w": power_w,
            "peak_power_w": peak_power_w,
            "energy_wh": 0.0,
            "energy_kwh": 0.0,
            "cost_eur": None,
            "below_finish_since": None,
            "start_threshold_w": start_threshold_w,
            "finish_threshold_w": finish_threshold_w,
            "finish_persistence_minutes": finish_persistence_minutes,
            "source": "mcp_energy_measurement",
        }

        measurements_ref.document(measurement_id).set(measurement_data)
        _register_active_measurement(chat_id, measurement_id)

        return json.dumps(
            {
                "status": "MEASUREMENT_STARTED",
                "measurement_id": measurement_id,
                "measurement_status": measurement_status,
                "power_entity_id": power_entity_id,
                "power_w": round(power_w, 3),
                "nombre_tarea": nombre_tarea,
                "modo": modo,
                "message": "Sesión de medición iniciada correctamente.",
            },
            ensure_ascii=False,
            indent=2,
        )

    except requests.exceptions.Timeout:
        return json.dumps({"status": "HA_TIMEOUT"})
    except requests.exceptions.ConnectionError:
        return json.dumps({"status": "HA_UNREACHABLE"})
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

_active_measurements = {}
_measurements_lock = threading.Lock()

def _register_active_measurement(chat_id: str, measurement_id: str):
    with _measurements_lock:
        _active_measurements[measurement_id] = str(chat_id)

def _remove_active_measurement(measurement_id: str):
    with _measurements_lock:
        _active_measurements.pop(measurement_id, None)

def _load_active_measurements():
    try:
        docs = db.collection_group("mediciones_consumo").stream()
        with _measurements_lock:
            for doc in docs:
                data = doc.to_dict()
                if data.get("status") not in {"waiting_for_start", "active"}:
                    continue
                measurement_id = data.get("measurement_id", doc.id)
                chat_id = data.get("chat_id")
                if measurement_id and chat_id:
                    _active_measurements[measurement_id] = str(chat_id)
    except Exception as e:
        print("Error cargando mediciones activas:", e)

def _read_power_w(chat_id: str, entity_id: str):
    ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
    if error:
        return None

    headers = {"Authorization": f"Bearer {ha_token}"}
    try:
        response = requests.get(f"{ha_url}/api/states/{entity_id}", headers=headers, timeout=5)
        if response.status_code != 200:
            return None

        data = response.json()
        value = data.get("state")
        attrs = data.get("attributes", {})
        if value in {None, "unknown", "unavailable"}:
            return None

        value = float(value)
        unit = attrs.get("unit_of_measurement")
        if unit == "kW":
            value *= 1000.0

        return value
    except Exception:
        return None

def _notificar_medicion_completada(
    chat_id: str,
    measurement_id: str,
    data: dict,
    energy_kwh: float,
    cost_eur: float,
    peak_power_w: float,
    usage_finished_at: datetime,
):
    if not MEASUREMENT_COMPLETED_URL:
        print("[MEASUREMENT] Falta MEASUREMENT_COMPLETED_URL.")
        return False

    duration_minutes = 0.0
    active_started_raw = data.get("active_started_at")
    if active_started_raw:
        try:
            active_started = datetime.fromisoformat(active_started_raw.replace("Z", "+00:00"))
            duration_minutes = max(0.0, (usage_finished_at - active_started).total_seconds() / 60.0)
        except Exception:
            duration_minutes = 0.0

    payload = {
        "chat_id": str(chat_id),
        "measurement_id": measurement_id,
        "nombre_tarea": data.get("nombre_tarea", "Medición de consumo"),
        "modo": data.get("modo"),
        "energy_kwh": energy_kwh,
        "cost_eur": cost_eur,
        "peak_power_w": peak_power_w,
        "duration_minutes": duration_minutes,
    }

    try:
        response = requests.post(MEASUREMENT_COMPLETED_URL, json=payload, timeout=5)
        if response.status_code not in (200, 201):
            print("[MEASUREMENT] Error notificando finalización:", response.status_code, response.text)
            return False
        print(f"[MEASUREMENT] {measurement_id} notificado por Telegram.")
        return True
    except Exception as e:
        print("[MEASUREMENT] Error enviando webhook:", e)
        return False

def _process_measurement_sample(chat_id: str, measurement_id: str):
    ref = db.collection("usuarios").document(str(chat_id)).collection("mediciones_consumo").document(measurement_id)
    doc = ref.get()
    if not doc.exists:
        _remove_active_measurement(measurement_id)
        return

    data = doc.to_dict()
    status = data.get("status")
    if status not in {"waiting_for_start", "active"}:
        _remove_active_measurement(measurement_id)
        return

    entity_id = data.get("power_entity_id")
    if not entity_id:
        return

    power_w = _read_power_w(chat_id, entity_id)
    if power_w is None:
        return

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    start_threshold = float(data.get("start_threshold_w", 5.0))
    finish_threshold = float(data.get("finish_threshold_w", 3.0))
    persistence_minutes = float(data.get("finish_persistence_minutes", 5.0))

    if status == "waiting_for_start":
        update = {"last_power_w": power_w, "last_sample_at": now_iso}
        if power_w >= start_threshold:
            update.update({
                "status": "active",
                "active_started_at": now_iso,
                "peak_power_w": power_w,
                "below_finish_since": None,
            })
            print(f"[MEASUREMENT] {measurement_id} ACTIVE at {power_w:.1f} W")
        ref.set(update, merge=True)
        return

    previous_power = float(data.get("last_power_w", power_w))
    previous_time_raw = data.get("last_sample_at")
    try:
        previous_time = datetime.fromisoformat(previous_time_raw.replace("Z", "+00:00"))
    except Exception:
        previous_time = now

    elapsed_seconds = max(0.0, (now - previous_time).total_seconds())
    # Trapezoidal integration: average power × elapsed time
    interval_wh = (previous_power + power_w) / 2.0 * elapsed_seconds / 3600.0
    total_wh = float(data.get("energy_wh", 0.0)) + interval_wh
    interval_kwh = interval_wh / 1000.0
    midpoint_utc = previous_time + (now - previous_time) / 2
    price_eur_kwh = obtener_precio_para_instante(chat_id, midpoint_utc)
    previous_cost = float(data.get("cost_eur") or 0.0)

    if price_eur_kwh is not None:
        interval_cost_eur = interval_kwh * price_eur_kwh
        total_cost_eur = previous_cost + interval_cost_eur
    else:
        total_cost_eur = previous_cost

    peak_power = max(float(data.get("peak_power_w", 0.0)), power_w)
    below_since_raw = data.get("below_finish_since")
    below_since = None
    if below_since_raw:
        try:
            below_since = datetime.fromisoformat(below_since_raw.replace("Z", "+00:00"))
        except Exception:
            below_since = None

    completed = False
    if power_w <= finish_threshold:
        if below_since is None:
            below_since = now
        low_seconds = (now - below_since).total_seconds()
        if low_seconds >= persistence_minutes * 60.0:
            completed = True
    else:
        below_since = None

    update = {
        "last_power_w": power_w,
        "last_sample_at": now_iso,
        "peak_power_w": peak_power,
        "energy_wh": total_wh,
        "energy_kwh": total_wh / 1000.0,
        "cost_eur": total_cost_eur,
        "last_price_eur_kwh": price_eur_kwh,
        "below_finish_since": below_since.isoformat() if below_since else None,
    }

    if completed:
        usage_finished_at = below_since if below_since is not None else now
        update.update({
            "status": "completed",
            "consumption_finished_at": usage_finished_at.isoformat(),
            "finished_at": now_iso,
        })
        print(f"[MEASUREMENT] {measurement_id} COMPLETED {total_wh / 1000.0:.4f} kWh")

    ref.set(update, merge=True)

    if completed:
        notification_sent = _notificar_medicion_completada(
            chat_id=chat_id,
            measurement_id=measurement_id,
            data=data,
            energy_kwh=total_wh / 1000.0,
            cost_eur=total_cost_eur,
            peak_power_w=peak_power,
            usage_finished_at=usage_finished_at,
        )
        ref.set(
            {
                "notification_status": "sent" if notification_sent else "failed",
                "notified_at": now_iso if notification_sent else None,
            },
            merge=True,
        )
        _remove_active_measurement(measurement_id)

def measurement_monitor_loop():
    print("[MEASUREMENT] Monitor energético iniciado.")
    _load_active_measurements()

    while True:
        with _measurements_lock:
            active = dict(_active_measurements)

        for measurement_id, chat_id in active.items():
            try:
                _process_measurement_sample(chat_id, measurement_id)
            except Exception as e:
                print("[MEASUREMENT] Error:", measurement_id, e)

        time.sleep(10)
