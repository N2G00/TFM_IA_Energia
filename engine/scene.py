"""
In-memory area-scene assembly and debounced Scene Sentinel triggering.

Replaces services/scene_monitor.py's Firestore+HA-pull scene builder
(construir_escena_semantica) and services/scene_trigger.py's polling-
cycle diff for the event-driven engine: the scene is built directly
from state.estado_actual (already populated by real HA push events),
and a change only "counts" once its area has been quiet for
DEBOUNCE_SECONDS - so a burst of events (someone walking through
turning on three lights) becomes one look, not three.

This intentionally does NOT try to detect specific situations
(TV+occupancy, AC+temperature, ...) - it only decides *when* an area
is worth handing to Scene Sentinel, which is where that discovery
actually happens (services/scene_worker.py + the Scene Sentinel
prompt), with real temporal evidence attached to each observation.
"""

import asyncio
import functools
import time

from services.scene_worker import procesar_escena_semantica_usuario

DEBOUNCE_SECONDS = 8
RECHECK_SECONDS = 900  # 15 minutes - same default as the old poll loop
SWEEP_INTERVAL_SECONDS = 3


def _area_key(observation: dict):
    return observation.get("area_id") or observation.get("area_name")


def marcar_area_sucia(state, observation: dict):
    """
    Called for every significant, monitorable observation. Cheap and
    synchronous - just records that this area changed, so the sweep
    knows to (eventually) take another look.
    """
    monitoring = observation.get("monitoring") or {}
    safety = observation.get("safety") or {}
    eligible = any(monitoring.values()) or safety.get("requires_trusted_policy")
    if not eligible:
        return

    area_key = _area_key(observation)
    if area_key is None:
        return

    state.area_last_dirty[area_key] = time.monotonic()


def _necesita_recheck_periodico(state, area_key: str, observations: list) -> bool:
    last_processed = state.area_last_processed.get(area_key, 0.0)
    if time.monotonic() - last_processed < RECHECK_SECONDS:
        return False

    return any(
        (obs.get("monitoring") or {}).get("watch_persistence")
        or (obs.get("monitoring") or {}).get("watch_baseline_deviation")
        or (obs.get("safety") or {}).get("requires_trusted_policy")
        for obs in observations
    )


def areas_listas(state) -> list:
    """
    Areas whose debounce window has elapsed (a real change, settled)
    or which are due for their periodic safety-net recheck.
    """
    now = time.monotonic()
    listas = set()
    for area_key, last_dirty in list(state.area_last_dirty.items()):
        if now - last_dirty >= DEBOUNCE_SECONDS:
            listas.add(area_key)
            del state.area_last_dirty[area_key]

    observations_by_area = {}
    for obs in state.estado_actual.values():
        key = _area_key(obs)
        if key is not None:
            observations_by_area.setdefault(key, []).append(obs)

    for area_key, observations in observations_by_area.items():
        if area_key in listas:
            continue
        if _necesita_recheck_periodico(state, area_key, observations):
            listas.add(area_key)

    return list(listas)


def construir_escena_en_memoria(state) -> dict:
    """
    Groups state.estado_actual (flat, per-entity) into the nested
    {areas: [{area_id, area_name, devices: [{device_id, device_name,
    observations: [...]}]}], unassigned: [...]} shape that
    services/scene_monitor.py's verification helpers and Scene
    Sentinel both expect.
    """
    areas: dict = {}
    unassigned_by_device: dict = {}

    def _device_bucket(container: dict, device_id, device_name):
        key = device_id or f"__no_device__:{device_name or ''}"
        if key not in container:
            container[key] = {"device_id": device_id, "device_name": device_name, "observations": []}
        return container[key]

    for entity_id, obs in state.estado_actual.items():
        observation = {
            "entity_id": entity_id,
            "semantic_name": obs.get("semantic_name"),
            "value": obs.get("value"),
            "unit": obs.get("unit"),
            "available": obs.get("available", True),
            "roles": obs.get("roles", []),
            "monitoring": obs.get("monitoring", {}),
            "safety": obs.get("safety", {}),
            "temporal": obs.get("temporal", {}),
            "confidence": obs.get("confidence", 1.0),
            # Without this, an actuator (climate, fan, cover...) is
            # reduced to its bare mode string - Scene Sentinel could
            # see "cool" but never the target/current temperature or
            # hvac_action that would let it tell "already at target,
            # safe to turn off" apart from "still working on it, far
            # from target". Generic for every entity, not specific to
            # any one domain - whatever HA reports, the LLM gets.
            "attributes": obs.get("attributes", {}),
        }

        area_key = _area_key(obs)
        if area_key is None:
            device_bucket = _device_bucket(unassigned_by_device, obs.get("device_id"), obs.get("device_name"))
            device_bucket["observations"].append(observation)
            continue

        if area_key not in areas:
            areas[area_key] = {"area_id": obs.get("area_id"), "area_name": obs.get("area_name"), "_devices": {}}

        device_bucket = _device_bucket(areas[area_key]["_devices"], obs.get("device_id"), obs.get("device_name"))
        device_bucket["observations"].append(observation)

    return {
        "status": "SUCCESS",
        "areas": [
            {
                "area_id": area["area_id"],
                "area_name": area["area_name"],
                "devices": list(area["_devices"].values()),
            }
            for area in areas.values()
        ],
        "unassigned": list(unassigned_by_device.values()),
    }


async def procesar_areas_pendientes(chat_id: str, state, household_context: dict, send_func, areas_pendientes=None):
    """
    services/scene_trigger.py's diff gate (reused inside
    procesar_escena_semantica_usuario) operates on the whole scene at
    once, exactly like the original Firestore-polling design - it
    always hands Scene Sentinel the full house, not an area slice, so
    it can notice relationships that span areas too. This sweep only
    decides *when* that whole-scene look is due: as soon as at least
    one area has a settled change or a periodic recheck is due.

    areas_listas(state) consumes debounced entries (it pops them from
    state.area_last_dirty), so it must only be called once per tick -
    callers that need to know upfront whether there's anything to do
    (to skip other unrelated work first) should call it themselves and
    pass the result in via areas_pendientes, rather than letting this
    function recompute it and silently drop those entries.

    procesar_escena_semantica_usuario does synchronous HTTP and
    Firestore calls, so it runs off the event loop via
    asyncio.to_thread - a slow Scene Sentinel round trip must not
    stall ingestion of new Home Assistant events.
    """
    if areas_pendientes is None:
        areas_pendientes = areas_listas(state)
    if not areas_pendientes:
        return

    scene = construir_escena_en_memoria(state)
    now = time.monotonic()
    for area_key in areas_pendientes:
        state.area_last_processed[area_key] = now

    try:
        resultado = await asyncio.to_thread(
            functools.partial(
                procesar_escena_semantica_usuario,
                chat_id,
                scene=scene,
                send_func=send_func,
                recheck_seconds=RECHECK_SECONDS,
                household_context=household_context,
            )
        )
    except Exception as e:
        print(f"[{chat_id}] Error procesando escena semántica: {e}")
        return

    status = resultado.get("status")
    if status not in {"NO_TRIGGER", "NO_NEW_EPISODE", "NO_NEW_CONTEXT_EPISODE", "SENTINEL_NO_ACTION"}:
        print(f"[{chat_id}] Escena semántica: {status}")
