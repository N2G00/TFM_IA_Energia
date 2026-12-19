import asyncio
import json
from datetime import datetime, timezone
from urllib.parse import urlparse
import websockets
from device_onboarding import registrar_entidad_desconocida
from engine.state import UserState
from engine.temporal import compute_temporal_context
from semantic import _normalizar_entidad_contexto

RECONNECT_DELAY_SECONDS = 5

def convertir_a_websocket_url(ha_url: str) -> str:
    parsed = urlparse(ha_url.rstrip("/"))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return f"{scheme}://{parsed.netloc}/api/websocket"

def estado_ha_a_entidad(state: dict) -> dict:
    if not state:
        return {}

    entity_id = state.get("entity_id", "")
    attrs = state.get("attributes", {})
    domain = entity_id.split(".", 1)[0] if "." in entity_id else None

    return {
        "entity_id": entity_id,
        "nombre": attrs.get("friendly_name", entity_id),
        "domain": domain,
        "device_class": attrs.get("device_class"),
        "state_class": attrs.get("state_class"),
        "state": state.get("state"),
        "unit": attrs.get("unit_of_measurement"),
        "available": state.get("state") not in {"unknown", "unavailable"},
        "last_changed": state.get("last_changed"),
        "last_updated": state.get("last_updated"),
        "attributes": attrs,
    }

def obtener_contexto_entidad(entity_id: str, registros: dict) -> dict:
    entity_registry = registros["entities"].get(entity_id, {})
    device_id = entity_registry.get("device_id")
    device = registros["devices"].get(device_id, {}) if device_id else {}

    area_id = entity_registry.get("area_id") or device.get("area_id")
    area_name = registros["areas"].get(area_id, {}).get("name") if area_id else None
    device_name = device.get("name_by_user") or device.get("name") or device.get("model")

    return {
        "device_id": device_id,
        "device_name": device_name,
        "manufacturer": device.get("manufacturer"),
        "model": device.get("model"),
        "area_id": area_id,
        "area_name": area_name,
        "entity_category": entity_registry.get("entity_category"),
    }

def enriquecer_entidad_semantica(entity: dict, contexto: dict) -> dict:
    enriched = dict(entity)
    enriched["manufacturer"] = contexto.get("manufacturer")
    enriched["model"] = contexto.get("model")
    enriched["device_name"] = contexto.get("device_name")
    return enriched

def observacion_monitorizable(normalizado: dict) -> bool:
    """
    Whether an observation is worth tracking at all, derived from the
    capability's own monitoring/safety metadata (semantic.py) instead
    of a hardcoded per-capability-name whitelist.
    """
    monitoring = normalizado.get("monitoring") or {}
    if any(monitoring.values()):
        return True

    safety = normalizado.get("safety") or {}
    if safety.get("requires_trusted_policy"):
        return True

    return bool(normalizado.get("profile_id") and normalizado.get("policy"))

NUMERIC_RELATIVE_CHANGE_THRESHOLD = 0.05

def cambio_es_significativo(value_type, previous_value, current_value):
    """
    Generic noise filter deciding whether a new value is different
    enough to bother updating/reacting to - not a safety judgment,
    just an epsilon. Replaces the old per-capability hardcoded
    absolute-threshold table (UMBRALES_CAMBIO) with one general
    relative-change rule, so no capability name needs a bespoke
    constant here.
    """
    if previous_value is None:
        return True

    if value_type in {"boolean", "enum", "string"}:
        return previous_value != current_value
    
    if value_type == "numeric":
        try:
            previous_number = float(previous_value)
            current_number = float(current_value)
        except (TypeError, ValueError):
            return False
        denominator = max(abs(previous_number), abs(current_number), 1.0)
        return abs(current_number - previous_number) / denominator >= NUMERIC_RELATIVE_CHANGE_THRESHOLD
    return False

async def enviar_comando(ws, command_id: int, command_type: str):
    await ws.send(json.dumps({"id": command_id, "type": command_type}))
    while True:
        response = json.loads(await ws.recv())
        if response.get("id") != command_id:
            continue
        if not response.get("success"):
            raise RuntimeError(f"HA rechazó {command_type}: {response}")
        return response.get("result")

async def suscribir_evento(ws, subscription_id: int, event_type: str):
    await ws.send(json.dumps({"id": subscription_id, "type": "subscribe_events", "event_type": event_type}))
    response = json.loads(await ws.recv())
    if not response.get("success"):
        raise RuntimeError(f"No se pudo suscribir a {event_type}: {response}")

async def cargar_registros_ha(ws) -> dict:
    entities = await enviar_comando(ws, 10, "config/entity_registry/list")
    devices = await enviar_comando(ws, 11, "config/device_registry/list")
    areas = await enviar_comando(ws, 12, "config/area_registry/list")

    return {
        "entities": {item["entity_id"]: item for item in entities if item.get("entity_id")},
        "devices": {item["id"]: item for item in devices if item.get("id")},
        "areas": {item["area_id"]: item for item in areas if item.get("area_id")},
    }

def _registrar_observacion(state: UserState, entity_id: str, normalized: dict, on_observation):
    """
    Updates history + estado_actual for one entity and, if the change
    is significant, invokes the on_observation hook 
    """
    previous = state.estado_actual.get(entity_id)
    previous_value = previous.get("value") if previous else None

    value = normalized.get("value")
    value_type = normalized.get("value_type")
    timestamp = normalized.get("last_updated")
    now = datetime.now(timezone.utc)

    history = state.historial[entity_id]
    if value is not None:
        history.append({"timestamp": now.timestamp(), "value": value})

    temporal = compute_temporal_context(
        list(history),
        last_changed=normalized.get("last_changed"),
        value=value,
        value_type=value_type,
        now=now,
    )

    observation = {**normalized, "temporal": temporal, "timestamp": timestamp or now.isoformat()}
    state.estado_actual[entity_id] = observation

    significativo = cambio_es_significativo(value_type, previous_value, value)
    if on_observation is not None:
        on_observation(
            state=state,
            entity_id=entity_id,
            observation=observation,
            previous_value=previous_value,
            significant=significativo,
        )

def _procesar_entidad(state: UserState, entity: dict, contexto: dict, on_observation):
    entity_id = entity.get("entity_id")
    if not entity_id:
        return

    entity_semantica = enriquecer_entidad_semantica(entity, contexto)
    normalized = _normalizar_entidad_contexto(entity_semantica)

    if normalized.get("capability") == "unknown":
        registrar_entidad_desconocida(entity, contexto)
        return
    if not observacion_monitorizable(normalized):
        return
    if not normalized.get("available", True):
        state.estado_actual.pop(entity_id, None)
        return

    normalized = {
        **normalized,
        "area_id": contexto.get("area_id"),
        "area_name": contexto.get("area_name"),
        "device_id": contexto.get("device_id"),
        "device_name": contexto.get("device_name"),
    }

    _registrar_observacion(state, entity_id, normalized, on_observation)

async def cargar_estado_inicial(ws, registros: dict, state: UserState, on_observation=None):
    states = await enviar_comando(ws, 13, "get_states")
    loaded = 0

    for raw_state in states:
        entity_id = raw_state.get("entity_id")
        if not entity_id:
            continue

        entity = estado_ha_a_entidad(raw_state)
        contexto = obtener_contexto_entidad(entity_id, registros)

        before = len(state.estado_actual)
        _procesar_entidad(state, entity, contexto, on_observation)
        if len(state.estado_actual) > before:
            loaded += 1

    print(f"[{state.chat_id}] Observaciones semánticas iniciales: {loaded}")

def procesar_evento_state_changed(registros: dict, data: dict, state: UserState, on_observation=None):
    entity_id = data.get("entity_id")
    new_state = data.get("new_state")
    if not entity_id or not new_state:
        return

    entity = estado_ha_a_entidad(new_state)
    contexto = obtener_contexto_entidad(entity_id, registros)
    _procesar_entidad(state, entity, contexto, on_observation)

async def observar_home_assistant_usuario(chat_id: str, ha_url: str, ha_token: str, state: UserState, on_observation=None):
    """
    One user's persistent websocket connection, with its own
    reconnect loop - mirrors the retry behaviour of the original
    single-tenant event_engine.py, parameterized per user and writing
    into that user's own UserState only.
    """
    ws_url = convertir_a_websocket_url(ha_url)
    while True:
        try:
            print(f"[{chat_id}] Conectando a Home Assistant: {ws_url}")

            async with websockets.connect(ws_url, ping_interval=20, ping_timeout=20) as ws:
                message = json.loads(await ws.recv())
                if message.get("type") != "auth_required":
                    raise RuntimeError("HA no solicitó autenticación.")

                await ws.send(json.dumps({"type": "auth", "access_token": ha_token}))
                auth_result = json.loads(await ws.recv())
                if auth_result.get("type") != "auth_ok":
                    raise RuntimeError("HA rechazó las credenciales.")

                print(f"[{chat_id}] Conexión autenticada.")

                registros = await cargar_registros_ha(ws)
                await cargar_estado_inicial(ws, registros, state, on_observation)

                await suscribir_evento(ws, 20, "state_changed")
                await suscribir_evento(ws, 21, "entity_registry_updated")
                await suscribir_evento(ws, 22, "device_registry_updated")
                await suscribir_evento(ws, 23, "area_registry_updated")

                print(f"[{chat_id}] Motor energético activo.")

                async for raw in ws:
                    message = json.loads(raw)
                    if message.get("type") != "event":
                        continue

                    event = message.get("event", {})
                    event_type = event.get("event_type")

                    if event_type in {"entity_registry_updated", "device_registry_updated", "area_registry_updated"}:
                        print(f"[{chat_id}] Registro de HA actualizado, recargando modelo local...")
                        break

                    if event_type != "state_changed":
                        continue

                    procesar_evento_state_changed(registros, event.get("data", {}), state, on_observation)

        except asyncio.CancelledError:
            raise

        except Exception as e:
            print(f"[{chat_id}] Error del agente local: {e}. Reintentando...")

        await asyncio.sleep(RECONNECT_DELAY_SECONDS)