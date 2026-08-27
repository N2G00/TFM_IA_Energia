import asyncio
import copy
import json
import os
from collections import defaultdict, deque
from urllib.parse import urlparse

import websockets

from cloud_reasoning import solicitar_razonamiento_cloud
from decision import decidir_senal
from device_onboarding import (
    obtener_pendientes,
    procesar_candidato_onboarding,
    registrar_entidad_desconocida,
)
from notification_policy import evaluar_notificacion
from notification_sender import enviar_notificacion
from semantic import _normalizar_entidad_contexto
from signals import detectar_senales


HA_URL = os.getenv("HA_URL")
HA_TOKEN = os.getenv("HA_TOKEN")

CAPACIDADES_MONITORIZADAS = {
    "occupancy",
    "temperature",
    "humidity",
    "co2",
    "pm25",
    "illuminance",
    "power",
    "switch_state",
    "light_state",
    "climate",
    "fan_state",
}

UMBRALES_CAMBIO = {
    "temperature": 0.3,
    "humidity": 2.0,
    "co2": 50.0,
    "pm25": 5.0,
    "illuminance": 10.0,
    "power": 2.0,
}

SIGNAL_EVALUATION_SECONDS = 10
ONBOARDING_EVALUATION_SECONDS = 60

HISTORIAL = defaultdict(
    lambda: deque(maxlen=300)
)

ESTADO_ACTUAL = {}
SENALES_ACTIVAS = {}


def validar_configuracion():

    if not HA_URL:
        raise RuntimeError(
            "Falta HA_URL."
        )

    if not HA_TOKEN:
        raise RuntimeError(
            "Falta HA_TOKEN."
        )


def observacion_monitorizable(
    normalizado: dict
) -> bool:

    capability = normalizado.get(
        "capability"
    )

    if (
        capability
        in CAPACIDADES_MONITORIZADAS
    ):
        return True

    return bool(
        normalizado.get(
            "profile_id"
        )
        and normalizado.get(
            "policy"
        )
    )


def convertir_a_websocket_url(
    ha_url: str
) -> str:

    parsed = urlparse(
        ha_url.rstrip("/")
    )

    scheme = (
        "wss"
        if parsed.scheme == "https"
        else "ws"
    )

    return (
        f"{scheme}://"
        f"{parsed.netloc}"
        "/api/websocket"
    )


def estado_ha_a_entidad(
    state: dict
) -> dict:

    if not state:
        return {}

    entity_id = state.get(
        "entity_id",
        ""
    )

    attrs = state.get(
        "attributes",
        {}
    )

    domain = (
        entity_id.split(
            ".",
            1
        )[0]
        if "." in entity_id
        else None
    )

    return {
        "entity_id": entity_id,

        "nombre": attrs.get(
            "friendly_name",
            entity_id
        ),

        "domain": domain,

        "device_class": attrs.get(
            "device_class"
        ),

        "state_class": attrs.get(
            "state_class"
        ),

        "state": state.get(
            "state"
        ),

        "unit": attrs.get(
            "unit_of_measurement"
        ),

        "available": (
            state.get("state")
            not in {
                "unknown",
                "unavailable",
            }
        ),

        "last_changed": state.get(
            "last_changed"
        ),

        "last_updated": state.get(
            "last_updated"
        ),
    }


async def enviar_comando(
    ws,
    command_id: int,
    command_type: str
):

    await ws.send(
        json.dumps({
            "id": command_id,
            "type": command_type,
        })
    )

    while True:

        response = json.loads(
            await ws.recv()
        )

        if (
            response.get("id")
            != command_id
        ):
            continue

        if not response.get(
            "success"
        ):

            raise RuntimeError(
                f"HA rechazó "
                f"{command_type}: "
                f"{response}"
            )

        return response.get(
            "result"
        )


async def suscribir_evento(
    ws,
    subscription_id: int,
    event_type: str
):

    await ws.send(
        json.dumps({
            "id": subscription_id,
            "type": "subscribe_events",
            "event_type": event_type,
        })
    )

    response = json.loads(
        await ws.recv()
    )

    if not response.get(
        "success"
    ):

        raise RuntimeError(
            f"No se pudo suscribir "
            f"a {event_type}: "
            f"{response}"
        )


async def cargar_registros_ha(
    ws
):

    entities = await enviar_comando(
        ws,
        10,
        "config/entity_registry/list"
    )

    devices = await enviar_comando(
        ws,
        11,
        "config/device_registry/list"
    )

    areas = await enviar_comando(
        ws,
        12,
        "config/area_registry/list"
    )

    entity_index = {
        item["entity_id"]: item
        for item in entities
        if item.get(
            "entity_id"
        )
    }

    device_index = {
        item["id"]: item
        for item in devices
        if item.get(
            "id"
        )
    }

    area_index = {
        item["area_id"]: item
        for item in areas
        if item.get(
            "area_id"
        )
    }

    print(
        f"Entidades HA: "
        f"{len(entity_index)}"
    )

    print(
        f"Dispositivos HA: "
        f"{len(device_index)}"
    )

    print(
        f"Áreas HA: "
        f"{len(area_index)}"
    )

    return {
        "entities": entity_index,
        "devices": device_index,
        "areas": area_index,
    }


def obtener_contexto_entidad(
    entity_id: str,
    registros: dict
):

    entity_registry = (
        registros[
            "entities"
        ].get(
            entity_id,
            {}
        )
    )

    device_id = (
        entity_registry.get(
            "device_id"
        )
    )

    device = (
        registros[
            "devices"
        ].get(
            device_id,
            {}
        )
        if device_id
        else {}
    )

    area_id = (
        entity_registry.get(
            "area_id"
        )
        or device.get(
            "area_id"
        )
    )

    area_name = (
        registros[
            "areas"
        ].get(
            area_id,
            {}
        ).get(
            "name"
        )
        if area_id
        else None
    )

    device_name = (
        device.get(
            "name_by_user"
        )
        or device.get(
            "name"
        )
        or device.get(
            "model"
        )
    )

    return {
        "device_id": device_id,

        "device_name": device_name,

        "manufacturer": device.get(
            "manufacturer"
        ),

        "model": device.get(
            "model"
        ),

        "area_id": area_id,

        "area_name": area_name,

        "entity_category": (
            entity_registry.get(
                "entity_category"
            )
        ),
    }


def enriquecer_entidad_semantica(
    entity: dict,
    contexto: dict
) -> dict:

    enriched = dict(
        entity
    )

    enriched[
        "manufacturer"
    ] = contexto.get(
        "manufacturer"
    )

    enriched[
        "model"
    ] = contexto.get(
        "model"
    )

    enriched[
        "device_name"
    ] = contexto.get(
        "device_name"
    )

    return enriched


def gestionar_entidad_desconocida(
    entity: dict,
    contexto: dict
):

    candidato = (
        registrar_entidad_desconocida(
            entity,
            contexto
        )
    )

    if candidato is None:
        return

    print(
        "\n=== NUEVA SEMÁNTICA "
        "DESCONOCIDA ==="
    )

    print(
        json.dumps(
            candidato,
            ensure_ascii=False,
            indent=2
        )
    )


def guardar_en_historial(
    entity_id,
    capability,
    value_type,
    value,
    timestamp
):

    HISTORIAL[
        entity_id
    ].append({
        "timestamp": timestamp,
        "capability": capability,
        "value_type": value_type,
        "value": value,
    })


def actualizar_estado_actual(
    entity_id,
    capability,
    value,
    unit,
    timestamp,
    state_changed_at,
    contexto,
    category=None,
    value_type=None,
    semantic_source=None,
    profile_id=None,
    detection=None,
    policy=None,
):

    ESTADO_ACTUAL[
        entity_id
    ] = {

        "capability": capability,

        "category": category,

        "value_type": value_type,

        "value": value,

        "unit": unit,

        "area_id": contexto.get(
            "area_id"
        ),

        "area_name": contexto.get(
            "area_name"
        ),

        "device_id": contexto.get(
            "device_id"
        ),

        "device_name": contexto.get(
            "device_name"
        ),

        "timestamp": timestamp,

        "state_changed_at": (
            state_changed_at
        ),

        "semantic_source": (
            semantic_source
        ),

        "profile_id": profile_id,

        "policy": policy,
        "detection": detection,
    }


def cambio_es_significativo(
    capability,
    value_type,
    previous_value,
    current_value
):

    if previous_value is None:
        return False

    if value_type in {
        "boolean",
        "enum",
        "string",
    }:

        return (
            previous_value
            != current_value
        )

    if value_type == "numeric":

        threshold = (
            UMBRALES_CAMBIO.get(
                capability
            )
        )

        if threshold is None:
            return False

        try:

            previous_number = float(
                previous_value
            )

            current_number = float(
                current_value
            )

        except (
            TypeError,
            ValueError
        ):
            return False

        return (
            abs(
                current_number
                - previous_number
            )
            >= threshold
        )

    return False


async def cargar_estado_inicial(
    ws,
    registros
):

    states = await enviar_comando(
        ws,
        13,
        "get_states"
    )

    ESTADO_ACTUAL.clear()

    loaded = 0

    for state in states:

        entity_id = state.get(
            "entity_id"
        )

        if not entity_id:
            continue

        entity = (
            estado_ha_a_entidad(
                state
            )
        )

        contexto = (
            obtener_contexto_entidad(
                entity_id,
                registros
            )
        )

        entity_semantica = (
            enriquecer_entidad_semantica(
                entity,
                contexto
            )
        )

        normalized = (
            _normalizar_entidad_contexto(
                entity_semantica
            )
        )

        capability = normalized.get(
            "capability"
        )

        if capability == "unknown":

            gestionar_entidad_desconocida(
                entity,
                contexto
            )

            continue

        if not observacion_monitorizable(
            normalized
        ):
            continue

        if not normalized.get(
            "available",
            True
        ):
            continue

        value = normalized.get(
            "value"
        )

        value_type = normalized.get(
            "value_type"
        )

        unit = normalized.get(
            "unit"
        )

        timestamp = normalized.get(
            "last_updated"
        )

        state_changed_at = (
            normalized.get(
                "last_changed"
            )
        )

        actualizar_estado_actual(
            entity_id=entity_id,
            capability=capability,
            value=value,
            unit=unit,
            timestamp=timestamp,
            state_changed_at=(
                state_changed_at
            ),
            contexto=contexto,
            category=normalized.get(
                "category"
            ),
            value_type=value_type,
            semantic_source=(
                normalized.get(
                    "semantic_source"
                )
            ),
            profile_id=normalized.get(
                "profile_id"
            ),
            policy=normalized.get(
                "policy"
            ),
            detection=normalized.get(
                "detection"
            ),
        )
        
        guardar_en_historial(
            entity_id,
            capability,
            value_type,
            value,
            timestamp
        )

        loaded += 1

    print(
        "Observaciones semánticas "
        f"iniciales: {loaded}"
    )


def procesar_evento_state_changed(
    registros,
    data
):

    entity_id = data.get(
        "entity_id"
    )

    new_state = data.get(
        "new_state"
    )

    old_state = data.get(
        "old_state"
    )

    if (
        not entity_id
        or not new_state
    ):
        return

    entity = (
        estado_ha_a_entidad(
            new_state
        )
    )

    contexto = (
        obtener_contexto_entidad(
            entity_id,
            registros
        )
    )

    entity_semantica = (
        enriquecer_entidad_semantica(
            entity,
            contexto
        )
    )

    normalized = (
        _normalizar_entidad_contexto(
            entity_semantica
        )
    )

    capability = normalized.get(
        "capability"
    )

    if capability == "unknown":

        gestionar_entidad_desconocida(
            entity,
            contexto
        )

        return

    if not observacion_monitorizable(
        normalized
    ):
        return

    current_available = normalized.get(
        "available",
        True
    )

    if not current_available:

        ESTADO_ACTUAL.pop(
            entity_id,
            None
        )

        return

    previous_normalized = None

    if old_state:

        previous_entity = (
            estado_ha_a_entidad(
                old_state
            )
        )

        previous_entity_semantica = (
            enriquecer_entidad_semantica(
                previous_entity,
                contexto
            )
        )

        previous_normalized = (
            _normalizar_entidad_contexto(
                previous_entity_semantica
            )
        )

    previous_available = (
        previous_normalized.get(
            "available",
            True
        )
        if previous_normalized
        else False
    )

    current_value = normalized.get(
        "value"
    )

    value_type = normalized.get(
        "value_type"
    )

    previous_value = (
        previous_normalized.get(
            "value"
        )
        if previous_normalized
        else None
    )

    unit = normalized.get(
        "unit"
    )

    timestamp = normalized.get(
        "last_updated"
    )

    state_changed_at = (
        normalized.get(
            "last_changed"
        )
    )

    guardar_en_historial(
        entity_id,
        capability,
        value_type,
        current_value,
        timestamp
    )

    actualizar_estado_actual(
        entity_id=entity_id,
        capability=capability,
        value=current_value,
        unit=unit,
        timestamp=timestamp,
        state_changed_at=(
            state_changed_at
        ),
        contexto=contexto,
        category=normalized.get(
            "category"
        ),
        value_type=value_type,
        semantic_source=(
            normalized.get(
                "semantic_source"
            )
        ),
        profile_id=normalized.get(
            "profile_id"
        ),
        policy=normalized.get(
            "policy"
        ),
        detection=normalized.get(
            "detection"
        ),
    )

    if not previous_available:
        return

    if not cambio_es_significativo(
        capability,
        value_type,
        previous_value,
        current_value
    ):
        return

    evento = {

        "area": {
            "id": contexto.get(
                "area_id"
            ),

            "name": contexto.get(
                "area_name"
            ),
        },

        "device": {
            "id": contexto.get(
                "device_id"
            ),

            "name": contexto.get(
                "device_name"
            ),
        },

        "observation": {
            "capability": capability,

            "value_type": value_type,

            "value": current_value,

            "unit": unit,

            "entity_id": entity_id,

            "timestamp": timestamp,
        },

        "previous_value": previous_value,
    }

    print(
        "\n--- CAMBIO LOCAL "
        "SIGNIFICATIVO ---"
    )

    print(
        json.dumps(
            evento,
            ensure_ascii=False,
            indent=2
        )
    )


def senal_sigue_activa(
    signal_id: str
) -> bool:

    senales_actuales = detectar_senales(
        estado_actual=ESTADO_ACTUAL,
        historial=HISTORIAL
    )

    return any(
        item.get(
            "signal_id"
        ) == signal_id
        for item
        in senales_actuales
    )


async def bucle_senales():

    global SENALES_ACTIVAS

    while True:

        try:

            señales = detectar_senales(
                estado_actual=ESTADO_ACTUAL,
                historial=HISTORIAL
            )

            current_map = {
                item["signal_id"]: item
                for item in señales
            }

            new_ids = (
                set(current_map)
                - set(SENALES_ACTIVAS)
            )

            resolved_ids = (
                set(SENALES_ACTIVAS)
                - set(current_map)
            )

            for signal_id in resolved_ids:

                print(
                    "\n=== SEÑAL RESUELTA ==="
                )

                print(
                    json.dumps(
                        SENALES_ACTIVAS[
                            signal_id
                        ],
                        ensure_ascii=False,
                        indent=2
                    )
                )

            SENALES_ACTIVAS = (
                current_map.copy()
            )

            for signal_id in new_ids:

                signal = current_map[
                    signal_id
                ]

                print(
                    "\n=== NUEVA SEÑAL LOCAL ==="
                )

                print(
                    json.dumps(
                        signal,
                        ensure_ascii=False,
                        indent=2
                    )
                )

                decision = decidir_senal(
                    signal
                )

                print(
                    "\n=== DECISIÓN LOCAL ==="
                )

                print(
                    json.dumps(
                        decision,
                        ensure_ascii=False,
                        indent=2
                    )
                )

                if not decision.get(
                    "should_call_cloud"
                ):
                    continue

                try:

                    context_snapshot = (
                        copy.deepcopy(
                            ESTADO_ACTUAL
                        )
                    )

                    resultado_cloud = (
                        await asyncio.to_thread(
                            solicitar_razonamiento_cloud,
                            signal,
                            decision,
                            context_snapshot
                        )
                    )

                    print(
                        "\n=== RAZONAMIENTO CLOUD ==="
                    )

                    print(
                        json.dumps(
                            resultado_cloud,
                            ensure_ascii=False,
                            indent=2
                        )
                    )

                    notification = (
                        evaluar_notificacion(
                            signal,
                            decision,
                            resultado_cloud
                        )
                    )

                    if (
                        notification.get(
                            "notify"
                        )
                        and not senal_sigue_activa(
                            signal_id
                        )
                    ):

                        notification = {
                            "notify": False,
                            "reason": (
                                "situación resuelta "
                                "durante el "
                                "razonamiento cloud"
                            ),
                            "level": None,
                            "message": None,
                            "requires_user_confirmation":
                                False,
                        }

                    print(
                        "\n=== POLÍTICA DE "
                        "NOTIFICACIÓN ==="
                    )

                    print(
                        json.dumps(
                            notification,
                            ensure_ascii=False,
                            indent=2
                        )
                    )

                    if notification.get(
                        "notify"
                    ):

                        try:

                            resultado_envio = (
                                await asyncio.to_thread(
                                    enviar_notificacion,
                                    notification,
                                    signal
                                )
                            )

                            print(
                                "\n=== NOTIFICACIÓN "
                                "ENVIADA ==="
                            )

                            print(
                                json.dumps(
                                    resultado_envio,
                                    ensure_ascii=False,
                                    indent=2
                                )
                            )

                        except Exception as e:

                            print(
                                "\nError enviando "
                                f"notificación: {e}"
                            )

                except Exception as e:

                    print(
                        "\nError en razonamiento "
                        f"cloud: {e}"
                    )

        except Exception as e:

            print(
                f"Error evaluando "
                f"señales: {e}"
            )

        await asyncio.sleep(
            SIGNAL_EVALUATION_SECONDS
        )

async def bucle_onboarding():

    while True:

        try:

            pendientes = (
                obtener_pendientes()
            )

            if pendientes:

                candidato = pendientes[0]

                entity_id = (
                    candidato
                    .get(
                        "metadata",
                        {}
                    )
                    .get(
                        "entity",
                        {}
                    )
                    .get(
                        "entity_id"
                    )
                )

                print(
                    "\n=== ONBOARDING "
                    "AUTOMÁTICO ==="
                )

                print(
                    f"Clasificando: "
                    f"{entity_id}"
                )

                resultado = (
                    await asyncio.to_thread(
                        procesar_candidato_onboarding,
                        candidato
                    )
                )

                print(
                    json.dumps(
                        resultado,
                        ensure_ascii=False,
                        indent=2
                    )
                )

        except Exception as e:

            print(
                f"Error en onboarding: {e}"
            )

        await asyncio.sleep(
            ONBOARDING_EVALUATION_SECONDS
        )


async def observar_home_assistant():

    validar_configuracion()

    ws_url = (
        convertir_a_websocket_url(
            HA_URL
        )
    )

    while True:

        tarea_senales = None
        tarea_onboarding = None

        try:

            print(
                "Conectando al Home "
                f"Assistant local: "
                f"{ws_url}"
            )

            async with websockets.connect(
                ws_url,
                ping_interval=20,
                ping_timeout=20,
            ) as ws:

                message = json.loads(
                    await ws.recv()
                )

                if (
                    message.get(
                        "type"
                    )
                    != "auth_required"
                ):

                    raise RuntimeError(
                        "HA no solicitó "
                        "autenticación."
                    )

                await ws.send(
                    json.dumps({
                        "type": "auth",

                        "access_token": (
                            HA_TOKEN
                        ),
                    })
                )

                auth_result = (
                    json.loads(
                        await ws.recv()
                    )
                )

                if (
                    auth_result.get(
                        "type"
                    )
                    != "auth_ok"
                ):

                    raise RuntimeError(
                        "HA rechazó "
                        "las credenciales."
                    )

                print(
                    "Conexión local "
                    "autenticada."
                )

                registros = (
                    await cargar_registros_ha(
                        ws
                    )
                )

                await cargar_estado_inicial(
                    ws,
                    registros
                )

                await suscribir_evento(
                    ws,
                    20,
                    "state_changed"
                )

                await suscribir_evento(
                    ws,
                    21,
                    "entity_registry_updated"
                )

                await suscribir_evento(
                    ws,
                    22,
                    "device_registry_updated"
                )

                await suscribir_evento(
                    ws,
                    23,
                    "area_registry_updated"
                )

                print(
                    "Agente energético "
                    "local activo."
                )

                print(
                    "Esperando cambios "
                    "de Home Assistant..."
                )

                tarea_senales = (
                    asyncio.create_task(
                        bucle_senales()
                    )
                )

                tarea_onboarding = (
                    asyncio.create_task(
                        bucle_onboarding()
                    )
                )

                async for raw in ws:

                    message = (
                        json.loads(
                            raw
                        )
                    )

                    if (
                        message.get(
                            "type"
                        )
                        != "event"
                    ):
                        continue

                    event = (
                        message.get(
                            "event",
                            {}
                        )
                    )

                    event_type = (
                        event.get(
                            "event_type"
                        )
                    )

                    if event_type in {
                        "entity_registry_updated",
                        "device_registry_updated",
                        "area_registry_updated",
                    }:

                        print(
                            "\nRegistro de "
                            "Home Assistant "
                            "actualizado."
                        )

                        print(
                            "Recargando modelo "
                            "local..."
                        )

                        break

                    if (
                        event_type
                        != "state_changed"
                    ):
                        continue

                    procesar_evento_state_changed(
                        registros,
                        event.get(
                            "data",
                            {}
                        )
                    )

        except asyncio.CancelledError:
            raise

        except Exception as e:

            print(
                f"Error del agente "
                f"local: {e}"
            )

            print(
                "Reintentando..."
            )

        finally:

            if tarea_senales:

                tarea_senales.cancel()

                try:

                    await tarea_senales

                except asyncio.CancelledError:
                    pass

            if tarea_onboarding:

                tarea_onboarding.cancel()

                try:

                    await tarea_onboarding

                except asyncio.CancelledError:
                    pass

        await asyncio.sleep(2)


if __name__ == "__main__":

    asyncio.run(
        observar_home_assistant()
    )