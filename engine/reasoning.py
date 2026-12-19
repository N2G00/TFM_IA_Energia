"""
Reacting to a single entity's freshly updated observation.

Three independent lanes, in priority order:

1. Explicit alarm (safety.semantics == "explicit_alarm") - bypasses
   everything, straight to a locally-composed DIRECT_ALERT. No LLM,
   no trusted-policy lookup: the alarm state itself is the evidence.

2. Trusted policy (safety.requires_trusted_policy) - a deterministic
   Firestore lookup (services/policy_resolver.py) against
   developer-curated thresholds. This is the ONLY place a numeric
   safety/health judgment is allowed to come from; nothing here or
   upstream invents one.

3. Declarative/immediate profile signal (signals.py) - purely
   data-driven from whatever a learned or builtin profile declares.
   Gated by decision.py before ever reaching the shared cloud
   reasoning webhook, and deduplicated per (chat_id, signal_id) so an
   ongoing condition becomes one notification, not one per event.

All three funnel into the same shared webhooks (`cloud_reasoning.py`,
`notification_sender.py`) that Scene Sentinel's area-level discoveries
(Phase 4) and the old Firestore-polling system already used.

Everything that can block on network I/O runs as a fire-and-forget
`asyncio.create_task`, never awaited inline from the websocket receive
loop - a slow LLM or webhook call must never stall ingestion of the
next Home Assistant event, for this user or any other.
"""

import asyncio
from datetime import datetime, timezone
from cloud_reasoning import solicitar_razonamiento_cloud
from decision import decidir_senal
from engine import scene as scene_engine
from notification_policy import evaluar_notificacion
from notification_sender import enviar_notificacion
from services.household import obtener_perfil_hogar
from services.policy_resolver import resolver_consultas_politica
from signals import _detectar_politicas_perfil, _detectar_reglas_declarativas

def _area_label(observation: dict) -> str:
    return observation.get("area_name") or "una zona del hogar"

async def _obtener_household_context(chat_id: str) -> dict:
    try:
        perfil = await asyncio.to_thread(obtener_perfil_hogar, chat_id)
    except Exception as e:
        print(f"[{chat_id}] Error obteniendo perfil del hogar: {e}")
        return {}
    if perfil.get("status") != "SUCCESS":
        return {}
    return perfil.get("household_profile", {})

# Lane 1: explicit alarms

def es_alarma_explicita(observation: dict) -> bool:
    safety = observation.get("safety") or {}
    return safety.get("semantics") == "explicit_alarm" and observation.get("value") is True

async def enviar_alerta_directa(chat_id: str, entity_id: str, observation: dict):
    capability = observation.get("capability", "alarma")
    signal = {
        "signal_id": (
            f"EXPLICIT_ALARM:"
            f"{observation.get('area_id') or observation.get('area_name') or 'sin_area'}:"
            f"{entity_id}"
        ),
        "type": capability.upper(),
        "area": {"id": observation.get("area_id"), "name": observation.get("area_name")},
        "device": {"id": observation.get("device_id"), "name": observation.get("device_name")},
        "entity_id": entity_id,
        "facts": {"capability": capability, "device_name": observation.get("device_name")},
        "assessment": {"severity": "critical", "confidence": 1.0},
    }

    notification = {
        "notify": True,
        "reason": "alarma explícita detectada",
        "level": "urgent",
        "message": (
            f"🚨 Alerta: {capability} detectado en {_area_label(observation)} "
            f"({observation.get('device_name') or entity_id})."
        ),
        "requires_user_confirmation": False,
    }

    try:
        await asyncio.to_thread(enviar_notificacion, notification, signal, chat_id)
        print(f"[{chat_id}] Alerta directa enviada: {signal['signal_id']}")
    except Exception as e:
        print(f"[{chat_id}] Error enviando alerta directa: {e}")

# Lane 2: trusted policy

async def verificar_politica_confiable(chat_id: str, entity_id: str, observation: dict, senales_activas: dict):
    query = {
        "semantic_name": observation.get("semantic_name") or observation.get("capability"),
        "value": observation.get("value"),
        "unit": observation.get("unit"),
    }

    try:
        policy = await asyncio.to_thread(resolver_consultas_politica, [query])
    except Exception as e:
        print(f"[{chat_id}] Error consultando trusted_policies: {e}")
        return

    results = policy.get("results") or []
    if not results:
        return

    result = results[0]
    if result.get("status") != "SUCCESS" or not result.get("matched"):
        return

    route = result.get("route")

    if route not in {"ALERT", "DIRECT_ALERT"}:
        return

    signal_id = (
        f"TRUSTED_POLICY:"
        f"{observation.get('area_id') or observation.get('area_name') or 'sin_area'}:"
        f"{entity_id}:{result.get('classification')}"
    )
    if signal_id in senales_activas:
        return
    senales_activas[signal_id] = result

    unit_suffix = f" {observation.get('unit')}" if observation.get("unit") else ""
    message = (
        f"{'🚨' if route == 'DIRECT_ALERT' else '⚠️'} "
        f"En {_area_label(observation)}, "
        f"\"{observation.get('capability')}\" = {observation.get('value')}{unit_suffix}. "
        f"La política verificada la clasifica como "
        f"\"{result.get('classification') or 'sin clasificación'}\"."
    )
    if result.get("message_hint"):
        message += f"\n\n👉 {result['message_hint']}"

    notification = {
        "notify": True,
        "reason": "política de confianza verificada",
        "level": "alert" if route == "ALERT" else "urgent",
        "message": message,
        "requires_user_confirmation": route != "DIRECT_ALERT",
    }

    signal = {
        "signal_id": signal_id,
        "type": "TRUSTED_POLICY_MATCH",
        "area": {"id": observation.get("area_id"), "name": observation.get("area_name")},
        "device": {"id": observation.get("device_id"), "name": observation.get("device_name")},
        "entity_id": entity_id,
        "facts": {
            "capability": observation.get("capability"),
            "value": observation.get("value"),
            "unit": observation.get("unit"),
            "trusted_policy_result": result,
        },
        "assessment": {"severity": "high" if route == "DIRECT_ALERT" else "medium", "confidence": 0.95},
    }

    try:
        await asyncio.to_thread(enviar_notificacion, notification, signal, chat_id)
        print(f"[{chat_id}] Notificación de política enviada: {signal_id}")
    except Exception as e:
        print(f"[{chat_id}] Error enviando notificación de política: {e}")

# Lane 3: declarative / immediate profile signals

def _detectar_senales_entidad(entity_id: str, observation: dict, history) -> list:
    ahora = datetime.now(timezone.utc)
    estado_single = {entity_id: observation}
    historial_single = {entity_id: list(history)}

    señales = []
    señales.extend(_detectar_reglas_declarativas(estado_single, historial_single, ahora))
    señales.extend(_detectar_politicas_perfil(estado_single))
    return señales

async def _resolver_y_notificar_declarativa(
    chat_id: str,
    signal: dict,
    decision: dict,
    observation: dict,
    entity_id: str,
    senales_activas: dict,
):
    signal_id = signal["signal_id"]

    try:
        household_context = await _obtener_household_context(chat_id)
        resultado_cloud = await asyncio.to_thread(
            solicitar_razonamiento_cloud,
            signal,
            decision,
            {entity_id: observation},
            household_context,
        )

        notification = evaluar_notificacion(signal, decision, resultado_cloud)

        if notification.get("notify") and signal_id not in senales_activas:
            return

        if notification.get("notify"):
            await asyncio.to_thread(enviar_notificacion, notification, signal, chat_id)
            print(f"[{chat_id}] Notificación enviada: {signal_id}")

    except Exception as e:
        print(f"[{chat_id}] Error en razonamiento cloud para {signal_id}: {e}")

def procesar_observacion_declarativa(chat_id: str, entity_id: str, observation: dict, history, state):
    """
    Synchronous and fast (no I/O) - safe to call inline from the
    websocket receive loop. Any cloud reasoning it decides to do is
    spawned as a background task (see module docstring).
    """
    señales = _detectar_senales_entidad(entity_id, observation, history)
    current_ids = {s["signal_id"] for s in señales}

    previous_ids = state.senales_por_entidad.get(entity_id, set())
    for resolved_id in previous_ids - current_ids:
        state.senales_activas.pop(resolved_id, None)
    state.senales_por_entidad[entity_id] = current_ids

    for signal in señales:
        signal_id = signal["signal_id"]
        if signal_id in state.senales_activas:
            continue

        state.senales_activas[signal_id] = signal
        decision = decidir_senal(signal)
        if not decision.get("should_call_cloud"):
            continue

        asyncio.create_task(
            _resolver_y_notificar_declarativa(
                chat_id, signal, decision, observation, entity_id, state.senales_activas
            )
        )

# Entry point used by engine/main.py's on_observation callback

def procesar_observacion(state, entity_id: str, observation: dict, significant: bool):
    if not significant:
        return

    scene_engine.marcar_area_sucia(state, observation)

    if es_alarma_explicita(observation):
        asyncio.create_task(enviar_alerta_directa(state.chat_id, entity_id, observation))
        return

    safety = observation.get("safety") or {}
    if safety.get("requires_trusted_policy"):
        asyncio.create_task(
            verificar_politica_confiable(state.chat_id, entity_id, observation, state.senales_activas)
        )

    procesar_observacion_declarativa(state.chat_id, entity_id, observation, state.historial[entity_id], state)
