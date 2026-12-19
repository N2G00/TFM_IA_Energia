import os

import uuid


from app_config import db

import requests

from services.scene_monitor import (
    construir_escena_semantica,
    extraer_consultas_politica_verificadas,
    extraer_observaciones_razonamiento_verificadas,
    _indexar_observaciones,
)

from services.scene_trigger import (
    evaluar_disparo_escena,
)

from services.policy_resolver import (
    resolver_consultas_politica,
)

from services.scene_dedup import (
    actualizar_episodios_politica,
    obtener_episodios_activos,
    actualizar_episodios_contextuales,
    resolver_episodios_contextuales,
)

SCENE_SENTINEL_URL = os.getenv("SCENE_SENTINEL_URL", "http://localhost:5678/webhook/scene-sentinel")


def _llamar_scene_sentinel(scene: dict, sentinel_url: str, household_context: dict | None = None) -> dict:
    try:
        response = requests.post(
            sentinel_url,
            json={"scene": scene, "household_context": household_context or {}},
            timeout=300,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as e:
        return {"status": "SENTINEL_ERROR", "message": str(e)}

    analysis = data.get("analysis")
    if not isinstance(analysis, dict):
        return {"status": "INVALID_SENTINEL_RESPONSE", "response": data}

    return {"status": "SUCCESS", "analysis": analysis}


def _indexar_escena(scene: dict) -> dict:
    index = {}

    def add_device(device: dict, area: dict):
        for observation in device.get("observations", []):
            entity_id = observation.get("entity_id")
            if not entity_id:
                continue
            index[entity_id] = {**observation, "device_name": device.get("device_name"), "area": area}

    for area in scene.get("areas", []):
        area_info = {"id": area.get("area_id"), "name": area.get("area_name")}
        for device in area.get("devices", []):
            add_device(device, area_info)

    for device in scene.get("unassigned", []):
        add_device(device, {"id": None, "name": "Hogar"})

    return index


def _preparar_resultados_politica(verified: dict, policy: dict) -> dict:
    queries = verified.get("queries", [])
    results = policy.get("results", [])

    candidates = []
    evaluated_entity_ids = []
    unresolved = []

    for index, query in enumerate(queries):
        if index >= len(results):
            break

        result = results[index]
        entity_id = query.get("entity_id")
        status = result.get("status")

        if status == "SUCCESS":
            if entity_id:
                evaluated_entity_ids.append(entity_id)
            if result.get("matched") is True and result.get("route") != "NO_ACTION":
                candidates.append({**result, "entity_id": entity_id})
        elif status == "POLICY_NOT_FOUND":
            unresolved.append({**result, "entity_id": entity_id})

    return {
        "candidates": candidates,
        "evaluated_entity_ids": evaluated_entity_ids,
        "unresolved": unresolved,
    }


def _reconstruir_observaciones_no_resueltas(scene: dict, entity_ids: set) -> list:
    """
    Ground-truth reconstruction, for entities whose trusted-policy
    query came back POLICY_NOT_FOUND (or matched with route=NO_ACTION),
    of the same observation shape extraer_observaciones_razonamiento_
    verificadas produces for REASON decisions.

    Deliberately does NOT reuse that function: it rejects any
    safety.requires_trusted_policy entity on purpose, as a guard
    against generic REASON-decision reasoning bypassing policy
    resolution (services/scene_monitor.py, "TRUSTED_POLICY_REQUIRED").
    Every entity handled here already went through policy resolution
    - it just found nothing - so that guard would (and did) reject
    all of them, silently discarding every unresolved observation.
    Like that function, this ignores the LLM's proposed value/unit and
    trusts only the real in-memory scene.
    """
    index = _indexar_observaciones(scene)

    observations = []

    for entity_id in entity_ids:
        observation = index.get(entity_id)

        if not observation:
            continue

        if observation.get("available") is not True:
            continue

        if observation.get("value") is None:
            continue

        if (observation.get("safety") or {}).get("semantics") == "explicit_alarm":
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
            "safety": observation.get("safety", {}),
            "temporal": observation.get("temporal", {}),
            "confidence": observation.get("confidence", 0),
        })

    return observations


def _area_dedup_key(area) -> str:
    if not isinstance(area, dict):
        return "__home__"

    raw = area.get("id") or area.get("name") or "__home__"

    return str(raw).strip().lower() or "__home__"


def _agrupar_nuevos_por_area(scene: dict, candidates: list[dict]) -> list[dict]:
    scene_index = _indexar_escena(scene)
    groups = {}

    for candidate in candidates:
        entity_id = candidate.get("entity_id")
        observation = scene_index.get(entity_id)
        if not observation:
            continue

        area = observation.get("area") or {"id": None, "name": "Hogar"}
        key = area.get("id") or area.get("name") or "__home__"
        group = groups.setdefault(key, {"area": area, "observations": [], "policies": []})

        group["observations"].append({
            "entity_id": entity_id,
            "semantic_name": observation.get("semantic_name"),
            "value": observation.get("value"),
            "unit": observation.get("unit"),
            "device_name": observation.get("device_name"),
        })
        group["policies"].append(candidate)

    return list(groups.values())


def _construir_payload(chat_id: str, group: dict, household_context: dict | None = None) -> dict:
    observations = group.get("observations", [])
    policies = group.get("policies", [])

    return {
        "chat_id": str(chat_id),
        "household_context": household_context or {},
        "signal": {
            "signal_id": str(uuid.uuid4()),
            "type": "trusted_scene_candidate",
            "area": group.get("area"),
            "facts": {"verified_observations": observations, "trusted_policy_results": policies},
            "assessment": {
                "source": "semantic_scene_worker",
                "policy_verified": True,
                "new_episode_count": len(policies),
            },
        },
        "decision": {"route": "REASON"},
        "area_context": observations,
    }


def _agrupar_observaciones_razonamiento_por_area(observations: list[dict]) -> list[dict]:
    groups = {}

    for observation in observations:
        area = observation.get("area") or {"id": None, "name": "Hogar"}
        key = area.get("id") or area.get("name") or "__home__"
        group = groups.setdefault(key, {"area": area, "observations": []})
        group["observations"].append(observation)

    return list(groups.values())


def _construir_payload_razonamiento(chat_id: str, group: dict, household_context: dict | None = None) -> dict:
    observations = group.get("observations", [])

    return {
        "chat_id": str(chat_id),
        "household_context": household_context or {},
        "signal": {
            "signal_id": str(uuid.uuid4()),
            "type": "semantic_scene_candidate",
            "area": group.get("area"),
            "facts": {"verified_observations": observations},
            "assessment": {
                "source": "semantic_scene_worker",
                "context_verified": True,
                "sentinel_decision": "REASON",
                "observation_count": len(observations),
                "episode_key": group.get("episode_key"),
            },
        },
        "decision": {"route": "REASON"},
        "area_context": observations,
    }


def _reevaluar_episodios_activos(chat_id: str, scene: dict) -> dict:
    active = obtener_episodios_activos(chat_id)
    if active.get("status") != "SUCCESS":
        return active

    episodes = active.get("episodes", [])
    if not episodes:
        return {
            "status": "SUCCESS",
            "active_count": 0,
            "query_count": 0,
            "current_candidates": [],
            "unresolved": [],
            "dedup": {
                "status": "SUCCESS",
                "new_count": 0,
                "suppressed_count": 0,
                "resolved_count": 0,
                "new_candidates": [],
                "suppressed": [],
                "resolved": [],
            },
        }

    scene_index = _indexar_escena(scene)
    queries = []
    seen = set()

    for episode in episodes:
        entity_id = episode.get("entity_id")
        if not entity_id or entity_id in seen:
            continue

        observation = scene_index.get(entity_id)
        if not observation:
            continue
        if observation.get("available") is not True:
            continue
        if observation.get("value") is None:
            continue

        seen.add(entity_id)

        queries.append({
            "entity_id": entity_id,
            "semantic_name": observation.get("semantic_name"),
            "value": observation.get("value"),
            "unit": observation.get("unit"),
        })

    if not queries:
        return {
            "status": "SUCCESS",
            "active_count": len(episodes),
            "query_count": 0,
            "current_candidates": [],
            "unresolved": [],
            "dedup": {
                "status": "SUCCESS",
                "new_count": 0,
                "suppressed_count": 0,
                "resolved_count": 0,
                "new_candidates": [],
                "suppressed": [],
                "resolved": [],
            },
        }

    policy = resolver_consultas_politica(queries)
    if policy.get("status") != "SUCCESS":
        return {"status": "POLICY_RECHECK_ERROR", "policy": policy}

    prepared = _preparar_resultados_politica({"queries": queries}, policy)

    dedup = actualizar_episodios_politica(
        chat_id,
        prepared["candidates"],
        prepared["evaluated_entity_ids"],
        allow_new=False,
    )

    if dedup.get("status") != "SUCCESS":
        return {"status": "DEDUP_RECHECK_ERROR", "dedup": dedup}

    return {
        "status": "SUCCESS",
        "active_count": len(episodes),
        "query_count": len(queries),
        "current_candidates": prepared["candidates"],
        "unresolved": prepared["unresolved"],
        "dedup": dedup,
    }


def procesar_escena_semantica_usuario(
    chat_id: str,
    scene: dict | None = None,
    send_func=None,
    recheck_seconds: float = 900,
    force: bool = False,
    sentinel_url: str | None = None,
    household_context: dict | None = None,
) -> dict:
    if scene is None:
        scene = construir_escena_semantica(chat_id)

    if scene.get("status") != "SUCCESS":
        return {"status": "SCENE_ERROR", "scene": scene}

    episode_recheck = _reevaluar_episodios_activos(chat_id, scene)
    if episode_recheck.get("status") != "SUCCESS":
        return {"status": "EPISODE_RECHECK_ERROR", "episode_recheck": episode_recheck}

    dedup_recheck = episode_recheck.get("dedup", {})
    force_policy_transition = (
        dedup_recheck.get("resolved_count", 0) > 0 and bool(episode_recheck.get("current_candidates"))
    )

    trigger = evaluar_disparo_escena(
        chat_id,
        scene,
        recheck_seconds=recheck_seconds,
        force=(force or force_policy_transition),
    )

    if trigger.get("status") != "TRIGGER":
        return {"status": "NO_TRIGGER", "trigger": trigger, "episode_recheck": episode_recheck}

    sentinel = _llamar_scene_sentinel(scene, sentinel_url or SCENE_SENTINEL_URL, household_context)
    if sentinel.get("status") != "SUCCESS":
        return sentinel

    analysis = sentinel["analysis"]
    decision = analysis.get("decision")

    user_attention = analysis.get("user_attention") or {}
    if user_attention.get("potentially_useful") is False:
        decision = "NO_ACTION"

    if decision == "NO_ACTION":
        context_resolution = resolver_episodios_contextuales(chat_id)

        if context_resolution.get("status") != "SUCCESS":
            return {
                "status": "CONTEXT_RESOLUTION_ERROR",
                "trigger": trigger,
                "decision": decision,
                "context_resolution": context_resolution,
                "episode_recheck": episode_recheck,
            }

        return {
            "status": "SENTINEL_NO_ACTION",
            "trigger": trigger,
            "decision": decision,
            "contextual_resolved_count": context_resolution.get("resolved_count", 0),
            "context_resolution": context_resolution,
            "episode_recheck": episode_recheck,
        }

    if decision == "REASON":
        verified_reasoning = extraer_observaciones_razonamiento_verificadas(scene, analysis)

        if verified_reasoning.get("status") != "SUCCESS":
            return {
                "status": "REASON_VERIFICATION_ERROR",
                "trigger": trigger,
                "verified_reasoning": verified_reasoning,
                "episode_recheck": episode_recheck,
            }

        verified_observations = verified_reasoning.get("observations", [])

        if not verified_observations:
            return {
                "status": "REASON_NO_VERIFIED_OBSERVATIONS",
                "trigger": trigger,
                "rejected": verified_reasoning.get("rejected", []),
                "episode_recheck": episode_recheck,
            }

        groups = _agrupar_observaciones_razonamiento_por_area(verified_observations)
        context_dedup = actualizar_episodios_contextuales(chat_id, groups)

        if context_dedup.get("status") != "SUCCESS":
            return {
                "status": "CONTEXT_DEDUP_ERROR",
                "trigger": trigger,
                "context_dedup": context_dedup,
                "episode_recheck": episode_recheck,
            }

        new_groups = context_dedup.get("new_groups", [])

        if not new_groups:
            return {
                "status": "NO_NEW_CONTEXT_EPISODE",
                "trigger": trigger,
                "sentinel_decision": decision,
                "verified_observation_count": len(verified_observations),
                "rejected_observations": verified_reasoning.get("rejected", []),
                "context_dedup": context_dedup,
                "episode_recheck": episode_recheck,
            }

        payloads = [
            _construir_payload_razonamiento(chat_id, group, household_context) for group in new_groups
        ]

        deliveries = []
        for payload in payloads:
            if send_func is None:
                deliveries.append({"status": "NOT_SENT", "reason": "NO_SEND_FUNCTION"})
                continue

            try:
                result = send_func(payload)

                downstream = result.get("n8n_response") if isinstance(result, dict) else None

                if not isinstance(downstream, dict):
                    downstream = result if isinstance(result, dict) else {}

                downstream_decision = downstream.get("decision")

                delivery = {"status": "SENT", "result": result, "downstream_decision": downstream_decision}

                if downstream_decision == "NO_ACTION":
                    area = payload.get("signal", {}).get("area") or {}
                    area_key = area.get("id") or area.get("name") or "__home__"
                    context_resolution = resolver_episodios_contextuales(
                        chat_id,
                        area_keys=[str(area_key).strip().lower()],
                    )
                    delivery["context_resolution"] = context_resolution

                deliveries.append(delivery)
            except Exception as e:
                deliveries.append({"status": "SEND_ERROR", "message": str(e)})

        return {
            "status": "SUCCESS",
            "trigger": trigger,
            "sentinel_decision": decision,
            "verified_observation_count": len(verified_observations),
            "rejected_observations": verified_reasoning.get("rejected", []),
            "new_context_episode_count": context_dedup.get("new_count", 0),
            "suppressed_context_count": context_dedup.get("suppressed_count", 0),
            "resolved_context_count": context_dedup.get("resolved_count", 0),
            "context_dedup": context_dedup,
            "payload_count": len(payloads),
            "deliveries": deliveries,
            "episode_recheck": episode_recheck,
        }

    if decision != "POLICY_REQUIRED":
        return {
            "status": "INVALID_SENTINEL_DECISION",
            "trigger": trigger,
            "decision": decision,
            "episode_recheck": episode_recheck,
        }

    verified = extraer_consultas_politica_verificadas(scene, analysis)
    if verified.get("status") != "SUCCESS":
        return {"status": "POLICY_QUERY_ERROR", "verified": verified}

    policy = resolver_consultas_politica(verified.get("queries", []))
    if policy.get("status") != "SUCCESS":
        return {"status": "POLICY_RESOLUTION_ERROR", "policy": policy}

    prepared = _preparar_resultados_politica(verified, policy)

    dedup = actualizar_episodios_politica(chat_id, prepared["candidates"], prepared["evaluated_entity_ids"])
    if dedup.get("status") != "SUCCESS":
        return {"status": "DEDUP_ERROR", "dedup": dedup}

    new_candidates = dedup.get("new_candidates", [])

    unresolved = prepared["unresolved"]

    unresolved_entity_ids = {u.get("entity_id") for u in unresolved if u.get("entity_id")}

    fallback_deliveries = []

    if unresolved_entity_ids:
        fallback_observations = _reconstruir_observaciones_no_resueltas(scene, unresolved_entity_ids)

        if fallback_observations:
            fallback_groups = _agrupar_observaciones_razonamiento_por_area(fallback_observations)

            dedup_groups = [
                {
                    "area": fallback_group.get("area"),
                    "observations": [{
                        "entity_id": (
                            "__unresolved_trusted_policy__:"
                            + _area_dedup_key(fallback_group.get("area"))
                        ),
                        "semantic_name": "unresolved_trusted_policy_deviation",
                        "value": True,
                    }],
                }
                for fallback_group in fallback_groups
            ]

            fallback_dedup = actualizar_episodios_contextuales(chat_id, dedup_groups)

            new_area_keys = (
                {_area_dedup_key(d.get("area")) for d in fallback_dedup.get("new_groups", [])}
                if fallback_dedup.get("status") == "SUCCESS"
                else set()
            )

            fallback_new_groups = [
                fallback_group
                for fallback_group in fallback_groups
                if _area_dedup_key(fallback_group.get("area")) in new_area_keys
            ]

            for group in fallback_new_groups:
                payload = _construir_payload_razonamiento(chat_id, group, household_context)

                if send_func is None:
                    fallback_deliveries.append({"status": "NOT_SENT", "reason": "NO_SEND_FUNCTION"})
                    continue

                try:
                    result = send_func(payload)
                    fallback_deliveries.append({"status": "SENT", "result": result})
                except Exception as e:
                    fallback_deliveries.append({"status": "SEND_ERROR", "message": str(e)})

    queried_entity_ids = {q.get("entity_id") for q in verified.get("queries", []) if q.get("entity_id")}

    all_observed_entity_ids = {
        o.get("entity_id") for o in analysis.get("observations", []) if o.get("entity_id")
    }

    leftover_entity_ids = all_observed_entity_ids - queried_entity_ids

    leftover_deliveries = []

    if leftover_entity_ids:
        leftover_observations = _reconstruir_observaciones_no_resueltas(scene, leftover_entity_ids)

        if leftover_observations:
            leftover_groups = _agrupar_observaciones_razonamiento_por_area(leftover_observations)

            leftover_dedup = actualizar_episodios_contextuales(chat_id, leftover_groups)

            leftover_new_groups = (
                leftover_dedup.get("new_groups", []) if leftover_dedup.get("status") == "SUCCESS" else []
            )

            for group in leftover_new_groups:
                payload = _construir_payload_razonamiento(chat_id, group, household_context)

                if send_func is None:
                    leftover_deliveries.append({"status": "NOT_SENT", "reason": "NO_SEND_FUNCTION"})
                    continue

                try:
                    result = send_func(payload)
                    leftover_deliveries.append({"status": "SENT", "result": result})
                except Exception as e:
                    leftover_deliveries.append({"status": "SEND_ERROR", "message": str(e)})

    if not new_candidates:
        if fallback_deliveries or leftover_deliveries:
            return {
                "status": "SUCCESS",
                "trigger": trigger,
                "sentinel_decision": decision,
                "policy_fallback": True,
                "unresolved": unresolved,
                "fallback_deliveries": fallback_deliveries,
                "leftover_deliveries": leftover_deliveries,
                "episode_recheck": episode_recheck,
            }

        return {
            "status": "NO_NEW_EPISODE",
            "trigger": trigger,
            "policy": policy,
            "dedup": dedup,
            "unresolved": unresolved,
            "episode_recheck": episode_recheck,
        }

    groups = _agrupar_nuevos_por_area(scene, new_candidates)

    payloads = [_construir_payload(chat_id, group, household_context) for group in groups]

    deliveries = []
    for payload in payloads:
        if send_func is None:
            deliveries.append({"status": "NOT_SENT", "reason": "NO_SEND_FUNCTION"})
            continue

        try:
            result = send_func(payload)
            deliveries.append({"status": "SENT", "result": result})
        except Exception as e:
            deliveries.append({"status": "SEND_ERROR", "message": str(e)})

    return {
        "status": "SUCCESS",
        "trigger": trigger,
        "sentinel_decision": decision,
        "verified_query_count": len(verified.get("queries", [])),
        "new_episode_count": len(new_candidates),
        "suppressed_count": dedup.get("suppressed_count", 0),
        "resolved_count": dedup.get("resolved_count", 0),
        "unresolved": unresolved,
        "payload_count": len(payloads),
        "deliveries": deliveries,
        "policy_fallback": bool(fallback_deliveries),
        "fallback_deliveries": fallback_deliveries,
        "leftover_deliveries": leftover_deliveries,
        "episode_recheck": episode_recheck,
    }
