import json
import re
import requests
from app_config import db

def _obtener_credenciales_ha(chat_id: str):
    user_doc = db.collection("usuarios").document(str(chat_id)).get()
    if not user_doc.exists:
        return None, None, "USER_NOT_FOUND"
    data = user_doc.to_dict()
    ha_url = data.get("ha_url")
    ha_token = data.get("ha_token")
    if not ha_url or not ha_token:
        return None, None, "HA_CREDENTIALS_MISSING"
    return ha_url.rstrip("/"), ha_token, None

def _descubrir_dispositivo_desde_entity_id(ha_url: str, ha_token: str, entity_id: str):
    if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", entity_id):
        raise ValueError("entity_id no válido")
    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json",
    }
    template = f"""
    {{% set e = "{entity_id}" %}}
    {{% set d = device_id(e) %}}
    {{{{
        {{
            "device_id": d,
            "name": device_name(d) if d else state_attr(e, "friendly_name"),
            "manufacturer": device_attr(d, "manufacturer") if d else none,
            "model": device_attr(d, "model") if d else none,
            "sw_version": device_attr(d, "sw_version") if d else none,
            "hw_version": device_attr(d, "hw_version") if d else none,
            "area_id": area_id(e) if area_id(e) else (area_id(d) if d else none),
            "area_name": area_name(e) if area_name(e) else (area_name(d) if d else none),
            "entities": device_entities(d) if d else [e]
        }}
        | to_json
    }}}}
    """
    res = requests.post(
        f"{ha_url}/api/template",
        headers=headers,
        json={"template": template},
        timeout=5,
    )
    if res.status_code in (401, 403):
        raise PermissionError("Home Assistant rechazó el token.")
    if res.status_code != 200:
        raise RuntimeError(f"Home Assistant respondió HTTP {res.status_code}: {res.text}")
    data = json.loads(res.text)
    if not data.get("device_id"):
        # Not every real entity belongs to a registered HA device (helpers,
        # template/demo entities, manually-set states, simulated test
        # entities...). Treat the entity itself as a single-entity virtual
        # device instead of refusing to register it - keyed by its own
        # entity_id, which is already unique and stable.
        data["device_id"] = entity_id
        data["is_virtual_device"] = True
    return data

def _obtener_info_entidad_ha(ha_url: str, ha_token: str, entity_id: str):
    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json",
    }
    res = requests.get(
        f"{ha_url}/api/states/{entity_id}",
        headers=headers,
        timeout=3,
    )
    if res.status_code != 200:
        return None
    item = res.json()
    attrs = item.get("attributes", {})
    return {
        "entity_id": entity_id,
        "domain": entity_id.split(".", 1)[0],
        "nombre": attrs.get("friendly_name", entity_id),
        "device_class": attrs.get("device_class"),
        "state_class": attrs.get("state_class"),
        "unit": attrs.get("unit_of_measurement"),
        "entity_category": attrs.get("entity_category"),
        "ultimo_estado": item.get("state"),
        "last_changed": item.get("last_changed"),
        "last_updated": item.get("last_updated"),
        "attributes": attrs,
    }

def _buscar_entidad_registrada(chat_id: str, entity_id: str):
    """
    Comprueba si una entity_id pertenece a algún dispositivo físico
    registrado por el usuario en dispositivos_v2.
    """
    devices_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos_v2")
    for device_doc in devices_ref.stream():
        entity_doc = device_doc.reference.collection("entidades").document(entity_id).get()
        if entity_doc.exists:
            return {
                "device_id": device_doc.id,
                "device": device_doc.to_dict(),
                "entity": entity_doc.to_dict(),
            }
    return None
