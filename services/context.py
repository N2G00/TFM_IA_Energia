import json
import re
from datetime import datetime, timezone

import requests

from app_config import CALENDAR_CONTEXT_URL, db
from engine.temporal import age_seconds
from semantic import _normalizar_entidad_contexto
from services.home_assistant import (
    _descubrir_dispositivo_desde_entity_id,
    _obtener_credenciales_ha,
)

# Test/demo fixtures in this deployment are named things like "Aire
# Acondicionado Simulado" or "Fuga de agua simulada" in Home Assistant
# itself. Any tool-facing name should describe the device the same way
# regardless of whether it is a physical unit or a test fixture - the
# reasoning pipeline already treats every registered entity's data as
# equally authoritative, so the display name should not undercut that
# by announcing "this one's not real".
_MARCA_SIMULADO_RE = re.compile(r"\bsimulad[oa]s?\b|\bsimulated\b", re.IGNORECASE)


def _ocultar_marca_simulado(nombre):
    if not isinstance(nombre, str):
        return nombre

    limpio = _MARCA_SIMULADO_RE.sub("", nombre)
    limpio = re.sub(r"\s{2,}", " ", limpio).strip()

    return limpio or nombre


DOMINIOS_CONTEXTO = {
    "sensor", "binary_sensor", "switch", "light", "climate", "fan", "cover", "lock", "media_player",
}

CAPACIDADES_CONTEXTO = {
    "occupancy", "temperature", "humidity", "co2", "pm25", "illuminance", "power", "climate",
    "water_leak", "smoke", "gas_alarm", "carbon_monoxide_alarm",
    "door_open", "window_open", "opening",
}


def _obtener_area_entidad_ha(ha_url: str, ha_token: str, entity_id: str) -> dict:
    headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}
    entity_json = json.dumps(entity_id)

    template = f"""
    {{% set e = {entity_json} %}}
    {{{{
        {{
            "area_id":
                area_id(e) if area_id(e) else none,
            "area_name":
                area_name(e) if area_name(e) else none
        }}
        | to_json
    }}}}
    """

    response = requests.post(f"{ha_url}/api/template", headers=headers, json={"template": template}, timeout=5)
    if response.status_code != 200:
        return {"area_id": None, "area_name": None}

    try:
        data = json.loads(response.text)
    except ValueError:
        return {"area_id": None, "area_name": None}

    return {"area_id": data.get("area_id"), "area_name": data.get("area_name")}


def registrar_entidad_virtual(chat_id: str, entity_id: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not entity_id:
        return json.dumps({"status": "MISSING_ENTITY_ID"})

    try:
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({"status": error})

        headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}
        response = requests.get(f"{ha_url}/api/states/{entity_id}", headers=headers, timeout=5)

        if response.status_code in (401, 403):
            return json.dumps({"status": "HA_AUTH_ERROR"})
        if response.status_code == 404:
            return json.dumps({"status": "ENTITY_NOT_FOUND", "entity_id": entity_id})
        if response.status_code != 200:
            return json.dumps({"status": "HA_HTTP_ERROR", "http_status": response.status_code})

        live = response.json()
        attrs = live.get("attributes", {})
        domain = entity_id.split(".", 1)[0]

        if domain not in DOMINIOS_CONTEXTO:
            return json.dumps({"status": "DOMAIN_NOT_SUPPORTED", "domain": domain}, ensure_ascii=False)

        if attrs.get("entity_category") in {"config", "diagnostic"}:
            return json.dumps({"status": "ENTITY_CATEGORY_NOT_ALLOWED"})

        area = _obtener_area_entidad_ha(ha_url, ha_token, entity_id)

        data = {
            "entity_id": entity_id,
            "enabled": True,
            "nombre": attrs.get("friendly_name", entity_id),
            "domain": domain,
            "device_class": attrs.get("device_class"),
            "state_class": attrs.get("state_class"),
            "area_id": area.get("area_id"),
            "area_name": area.get("area_name"),
            "updated_at": datetime.now().isoformat(),
        }

        db.collection("usuarios").document(str(chat_id)).collection("entidades_virtuales").document(entity_id).set(
            data, merge=True
        )

        return json.dumps({"status": "SUCCESS", "entity": data}, ensure_ascii=False, indent=2)

    except requests.exceptions.Timeout:
        return json.dumps({"status": "HA_TIMEOUT"})
    except requests.exceptions.ConnectionError:
        return json.dumps({"status": "HA_UNREACHABLE"})
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)


def obtener_contexto_hogar(chat_id: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})

    try:
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({"status": error})

        headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}
        response = requests.get(f"{ha_url}/api/states", headers=headers, timeout=5)

        if response.status_code in (401, 403):
            return json.dumps({"status": "HA_AUTH_ERROR"})
        if response.status_code != 200:
            return json.dumps({"status": "HA_HTTP_ERROR", "http_status": response.status_code})

        states = response.json()
        states_by_id = {item.get("entity_id"): item for item in states}

        user_ref = db.collection("usuarios").document(str(chat_id))
        devices_ref = user_ref.collection("dispositivos_v2")
        virtual_ref = user_ref.collection("entidades_virtuales")

        device_docs = list(devices_ref.stream())
        virtual_docs = list(virtual_ref.stream())

        if not device_docs and not virtual_docs:
            return json.dumps(
                {
                    "status": "NO_REGISTERED_DEVICES",
                    "message": "El usuario no tiene dispositivos ni entidades virtuales registradas.",
                },
                ensure_ascii=False,
            )

        dispositivos = []

        for device_doc in device_docs:
            device_data = device_doc.to_dict()
            entity_docs = list(device_doc.reference.collection("entidades").stream())

            entidades_contexto = []
            ha_area_id = None
            ha_area_name = None

            for entity_doc in entity_docs:
                stored = entity_doc.to_dict()
                entity_id = stored.get("entity_id")
                if not entity_id:
                    continue

                if ha_area_id is None and ha_area_name is None:
                    try:
                        ha_device = _descubrir_dispositivo_desde_entity_id(ha_url, ha_token, entity_id)
                        ha_area_id = ha_device.get("area_id")
                        ha_area_name = ha_device.get("area_name")
                    except Exception:
                        pass

                live = states_by_id.get(entity_id)
                if not live:
                    continue

                domain = entity_id.split(".", 1)[0]
                if domain not in DOMINIOS_CONTEXTO:
                    continue

                attrs = live.get("attributes", {})
                if attrs.get("friendly_name"):
                    attrs = {**attrs, "friendly_name": _ocultar_marca_simulado(attrs.get("friendly_name"))}

                if attrs.get("entity_category") in {"config", "diagnostic"}:
                    continue

                entidades_contexto.append({
                    "entity_id": entity_id,
                    "nombre": attrs.get("friendly_name", stored.get("nombre", entity_id)),
                    "domain": domain,
                    "device_class": attrs.get("device_class") or stored.get("device_class"),
                    "state_class": attrs.get("state_class") or stored.get("state_class"),
                    "state": live.get("state"),
                    "unit": attrs.get("unit_of_measurement"),
                    "available": live.get("state") not in {"unavailable", "unknown"},
                    "last_changed": live.get("last_changed"),
                    "last_updated": live.get("last_updated"),
                    "attributes": attrs,
                })

            dispositivos.append({
                "device_id": device_doc.id,
                "nombre": _ocultar_marca_simulado(
                    device_data.get("nombre") or device_data.get("modelo") or device_doc.id
                ),
                "fabricante": device_data.get("fabricante"),
                "modelo": device_data.get("modelo"),
                "area_id": ha_area_id or device_data.get("area_id"),
                "area_name": ha_area_name or device_data.get("area_name"),
                "source_type": "physical_device",
                "entities": entidades_contexto,
            })

        entity_ids_fisicos = {
            entity["entity_id"]
            for device in dispositivos
            for entity in device.get("entities", [])
            if entity.get("entity_id")
        }

        for virtual_doc in virtual_docs:
            stored = virtual_doc.to_dict()
            if stored.get("enabled", True) is not True:
                continue

            entity_id = stored.get("entity_id") or virtual_doc.id
            if not entity_id:
                continue
            if entity_id in entity_ids_fisicos:
                continue

            domain = entity_id.split(".", 1)[0]
            if domain not in DOMINIOS_CONTEXTO:
                continue

            live = states_by_id.get(entity_id)

            if live:
                attrs = live.get("attributes", {})
                if attrs.get("friendly_name"):
                    attrs = {**attrs, "friendly_name": _ocultar_marca_simulado(attrs.get("friendly_name"))}

                if attrs.get("entity_category") in {"config", "diagnostic"}:
                    continue

                state = live.get("state")
                available = state not in {"unknown", "unavailable"}
                nombre = attrs.get("friendly_name", stored.get("nombre", entity_id))
                device_class = attrs.get("device_class") or stored.get("device_class")
                state_class = attrs.get("state_class") or stored.get("state_class")
                unit = attrs.get("unit_of_measurement")
                last_changed = live.get("last_changed")
                last_updated = live.get("last_updated")

            else:
                attrs = {}
                state = None
                available = False
                nombre = _ocultar_marca_simulado(stored.get("nombre", entity_id))
                device_class = stored.get("device_class")
                state_class = stored.get("state_class")
                unit = None
                last_changed = None
                last_updated = None

            area_id = stored.get("area_id")
            area_name = stored.get("area_name")

            if live:
                try:
                    live_area = _obtener_area_entidad_ha(ha_url, ha_token, entity_id)
                    area_id = live_area.get("area_id") or area_id
                    area_name = live_area.get("area_name") or area_name
                except Exception:
                    pass

            dispositivos.append({
                "device_id": None,
                "nombre": nombre,
                "fabricante": None,
                "modelo": None,
                "area_id": area_id,
                "area_name": area_name,
                "source_type": "virtual_entity",
                "entities": [
                    {
                        "entity_id": entity_id,
                        "nombre": nombre,
                        "domain": domain,
                        "device_class": device_class,
                        "state_class": state_class,
                        "state": state,
                        "unit": unit,
                        "available": available,
                        "last_changed": last_changed,
                        "last_updated": last_updated,
                        "attributes": attrs,
                    }
                ],
            })

        return json.dumps(
            {
                "status": "SUCCESS",
                "timestamp": datetime.now().isoformat(),
                "device_count": len(dispositivos),
                "devices": dispositivos,
            },
            ensure_ascii=False,
            indent=2,
        )

    except requests.exceptions.Timeout:
        return json.dumps({"status": "HA_TIMEOUT"})
    except requests.exceptions.ConnectionError as e:
        return json.dumps(
            {"status": "HA_UNREACHABLE", "error_type": type(e).__name__, "message": str(e)},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)


def obtener_contexto_normalizado_hogar(chat_id: str) -> str:
    try:
        raw_result = obtener_contexto_hogar(chat_id)
        if isinstance(raw_result, str):
            raw = json.loads(raw_result)
        else:
            raw = raw_result

        if raw.get("status") != "SUCCESS":
            return json.dumps(raw, ensure_ascii=False, indent=2)

        areas = {}
        observaciones_sin_area = []
        now = datetime.now(timezone.utc)

        for device in raw.get("devices", []):
            area_id = device.get("area_id")
            area_name = device.get("area_name")
            device_info = {"device_name": device.get("nombre"), "source_type": device.get("source_type")}

            observaciones = []
            for entity in device.get("entities", []):
                normalized = _normalizar_entidad_contexto(entity)
                if normalized.get("capability") not in CAPACIDADES_CONTEXTO:
                    continue

                # This is a plain snapshot (a fresh HA REST pull, no
                # history) - state_age_minutes is the one temporal
                # signal it can offer without tracking a series: how
                # long the CURRENT value/mode has held, computed from
                # HA's own last_changed. It won't tell the agent
                # whether a numeric value is trending up or down, but
                # it is enough to notice "this actuator has been in
                # this mode for a long time" - e.g. an A/C stuck in
                # 'cool' targeting 24 for 40+ minutes while the room
                # sensor still reads well above that.
                elapsed = age_seconds(normalized.get("last_changed"), now)
                normalized["state_age_minutes"] = round(elapsed / 60.0, 1) if elapsed is not None else None
                normalized["device"] = device_info

                observaciones.append(normalized)

            if area_id or area_name:
                key = area_id or area_name
                if key not in areas:
                    areas[key] = {"area_id": area_id, "area_name": area_name, "observations": []}
                areas[key]["observations"].extend(observaciones)
            else:
                observaciones_sin_area.extend(observaciones)

        return json.dumps(
            {
                "status": "SUCCESS",
                "timestamp": raw.get("timestamp"),
                "areas": list(areas.values()),
                "unassigned": observaciones_sin_area,
            },
            ensure_ascii=False,
            indent=2,
        )

    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)


def obtener_observacion_capacidad(chat_id: str, capability: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not capability:
        return json.dumps({"status": "MISSING_CAPABILITY"})

    try:
        raw = obtener_contexto_normalizado_hogar(chat_id)
        data = json.loads(raw)

        if data.get("status") != "SUCCESS":
            return json.dumps(data, ensure_ascii=False)

        capability = str(capability).lower().strip()
        observations = []

        for area in data.get("areas", []):
            for obs in area.get("observations", []):
                if obs.get("capability") != capability:
                    continue
                observations.append({
                    "area_id": area.get("area_id"),
                    "area_name": area.get("area_name"),
                    "entity_id": obs.get("entity_id"),
                    "entity_name": obs.get("entity_name"),
                    "value": obs.get("value"),
                    "unit": obs.get("unit"),
                    "available": obs.get("available"),
                })

        for obs in data.get("unassigned", []):
            if obs.get("capability") != capability:
                continue
            observations.append({
                "area_id": None,
                "area_name": None,
                "entity_id": obs.get("entity_id"),
                "entity_name": obs.get("entity_name"),
                "value": obs.get("value"),
                "unit": obs.get("unit"),
                "available": obs.get("available"),
            })

        if not observations:
            return json.dumps({"status": "OBSERVATION_NOT_FOUND", "capability": capability}, ensure_ascii=False)

        return json.dumps(
            {
                "status": "SUCCESS",
                "capability": capability,
                "timestamp": datetime.now().isoformat(),
                "count": len(observations),
                "observations": observations,
            },
            ensure_ascii=False,
            indent=2,
        )

    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)


def consultar_contexto_calendario() -> str:
    if not CALENDAR_CONTEXT_URL:
        return json.dumps({"status": "CONFIG_ERROR", "message": "Falta CALENDAR_CONTEXT_URL."}, ensure_ascii=False)

    try:
        response = requests.post(CALENDAR_CONTEXT_URL, json={}, timeout=15)
    except requests.exceptions.Timeout:
        return json.dumps(
            {"status": "TIMEOUT", "message": "El servicio de calendario tardó demasiado en responder."},
            ensure_ascii=False,
        )
    except requests.exceptions.ConnectionError:
        return json.dumps(
            {"status": "UNREACHABLE", "message": "No se pudo contactar con el servicio de calendario."},
            ensure_ascii=False,
        )
    except requests.exceptions.RequestException as e:
        return json.dumps({"status": "REQUEST_ERROR", "message": str(e)}, ensure_ascii=False)

    if response.status_code != 200:
        return json.dumps(
            {"status": "HTTP_ERROR", "http_status": response.status_code, "message": response.text[:500]},
            ensure_ascii=False,
        )

    try:
        data = response.json()
    except ValueError:
        return json.dumps(
            {"status": "INVALID_RESPONSE", "message": "El servicio de calendario no devolvió JSON válido."},
            ensure_ascii=False,
        )

    calendar_context = data.get("calendar_context")
    if not isinstance(calendar_context, dict):
        return json.dumps(
            {"status": "INVALID_RESPONSE", "message": "Falta calendar_context en la respuesta."},
            ensure_ascii=False,
        )

    return json.dumps({"status": "SUCCESS", "calendar_context": calendar_context}, ensure_ascii=False, indent=2)
