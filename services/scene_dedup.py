import hashlib
import json
from datetime import datetime, timezone

from app_config import db

COLLECTION = "semantic_policy_episodes"
CONTEXT_COLLECTION = "semantic_context_episodes"

POLICY_EPISODE_RENOTIFY_COOLDOWN_SECONDS = 600

CONTEXT_EPISODE_RENOTIFY_COOLDOWN_SECONDS = 600

def _context_area_key(area: dict | None) -> str:
    if not isinstance(area, dict):
        return "__home__"
    raw = area.get("id") or area.get("name") or "__home__"
    value = str(raw).strip().lower()
    return value or "__home__"


def _context_value_identity(value) -> dict:

    if isinstance(value, bool):
        return {"kind": "boolean", "value": value}

    if isinstance(value, (int, float)):
        return {"kind": "numeric"}

    if isinstance(value, str):
        return {"kind": "categorical", "value": value.strip().lower()}

    if value is None:
        return {"kind": "none"}

    return {"kind": "other", "value": str(value)}


def _context_observation_snapshot(observation: dict) -> dict:
    return {
        "entity_id": observation.get("entity_id"),
        "semantic_name": observation.get("semantic_name"),
        "value": observation.get("value"),
        "unit": observation.get("unit"),
        "device_name": observation.get("device_name"),
    }


def _context_episode_key(group: dict) -> str:
    area = group.get("area")
    observations = []

    for observation in group.get("observations", []):
        if not isinstance(observation, dict):
            continue
        entity_id = observation.get("entity_id")
        if not entity_id:
            continue

        semantic_name = observation.get("semantic_name")
        observations.append({
            "entity_id": str(entity_id),
            "semantic_name": str(semantic_name).strip().lower() if semantic_name else None,
            "state": _context_value_identity(observation.get("value")),
        })

    observations.sort(key=lambda item: item["entity_id"])

    identity = {"area_key": _context_area_key(area), "observations": observations}
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def actualizar_episodios_contextuales(chat_id: str, groups: list[dict], allow_new: bool = True) -> dict:
    if not isinstance(groups, list):
        return {"status": "INVALID_GROUPS"}

    collection = db.collection("usuarios").document(str(chat_id)).collection(CONTEXT_COLLECTION)
    now = _now()

    active_keys = set()
    evaluated_area_keys = set()

    new_groups = []
    suppressed = []
    resolved = []

    for group in groups:
        if not isinstance(group, dict):
            continue

        area = group.get("area")
        area_key = _context_area_key(area)

        raw_observations = group.get("observations", [])
        if not isinstance(raw_observations, list):
            continue

        observations = [
            observation
            for observation in raw_observations
            if isinstance(observation, dict) and observation.get("entity_id")
        ]
        if not observations:
            continue

        evaluated_area_keys.add(area_key)

        normalized_group = {
            "area": area if isinstance(area, dict) else None,
            "observations": observations,
        }
        key = _context_episode_key(normalized_group)
        active_keys.add(key)

        ref = collection.document(key)
        snap = ref.get()
        existing = snap.to_dict() if snap.exists else None

        entity_ids = sorted({
            str(observation.get("entity_id")) for observation in observations if observation.get("entity_id")
        })
        snapshots = [_context_observation_snapshot(observation) for observation in observations]

        if existing and existing.get("active") is True:

            first_seen_at = _parse_iso(existing.get("first_seen_at"))
            now_parsed = _parse_iso(now)

            due_for_reminder = (
                first_seen_at is not None
                and now_parsed is not None
                and (now_parsed - first_seen_at).total_seconds() >= CONTEXT_EPISODE_RENOTIFY_COOLDOWN_SECONDS
            )

            if not due_for_reminder:
                ref.set(
                    {"last_seen_at": now, "last_observations": snapshots, "entity_ids": entity_ids},
                    merge=True,
                )
                suppressed.append({
                    "episode_key": key,
                    "area_key": area_key,
                    "entity_ids": entity_ids,
                    "reason": "ALREADY_ACTIVE",
                })
                continue

        if not allow_new:
            continue

        previous_count = 0
        if existing:
            previous_count = int(existing.get("episode_count", 0))

        data = {
            "episode_key": key,
            "area_key": area_key,
            "area": area if isinstance(area, dict) else None,
            "entity_ids": entity_ids,
            "active": True,
            "first_seen_at": now,
            "last_seen_at": now,
            "resolved_at": None,
            "last_observations": snapshots,
            "episode_count": previous_count + 1,
        }

        ref.set(data, merge=True)
        new_groups.append({**group, "episode_key": key})

    for doc in collection.stream():
        data = doc.to_dict() or {}
        if data.get("active") is not True:
            continue

        area_key = data.get("area_key")
        if area_key not in evaluated_area_keys:
            continue
        if doc.id in active_keys:
            continue

        doc.reference.set({"active": False, "resolved_at": now, "last_seen_at": now}, merge=True)
        resolved.append({"episode_key": doc.id, "area_key": area_key, "entity_ids": data.get("entity_ids", [])})

    return {
        "status": "SUCCESS",
        "new_count": len(new_groups),
        "suppressed_count": len(suppressed),
        "resolved_count": len(resolved),
        "new_groups": new_groups,
        "suppressed": suppressed,
        "resolved": resolved,
    }


def resolver_episodios_contextuales(chat_id: str, area_keys: list[str] | None = None) -> dict:
    if area_keys is not None and not isinstance(area_keys, list):
        return {"status": "INVALID_AREA_KEYS"}

    collection = db.collection("usuarios").document(str(chat_id)).collection(CONTEXT_COLLECTION)

    selected = None
    if area_keys is not None:
        selected = {str(area_key).strip().lower() for area_key in area_keys if area_key}

    now = _now()
    resolved = []

    for doc in collection.stream():
        data = doc.to_dict() or {}
        if data.get("active") is not True:
            continue

        area_key = data.get("area_key")
        if selected is not None and area_key not in selected:
            continue

        doc.reference.set({"active": False, "resolved_at": now, "last_seen_at": now}, merge=True)
        resolved.append({"episode_key": doc.id, "area_key": area_key, "entity_ids": data.get("entity_ids", [])})

    return {"status": "SUCCESS", "resolved_count": len(resolved), "resolved": resolved}


def obtener_episodios_contextuales_activos(chat_id: str) -> dict:
    collection = db.collection("usuarios").document(str(chat_id)).collection(CONTEXT_COLLECTION)

    episodes = []
    for doc in collection.stream():
        data = doc.to_dict() or {}
        if data.get("active") is not True:
            continue
        episodes.append({**data, "episode_key": doc.id})

    return {"status": "SUCCESS", "count": len(episodes), "episodes": episodes}

def _now():
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value):
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)

    return parsed


def _episode_key(candidate: dict) -> str:
    identity = {
        "entity_id": candidate.get("entity_id"),
        "policy_id": candidate.get("policy_id"),
        "classification": candidate.get("classification"),
        "route": candidate.get("route"),
    }
    raw = json.dumps(identity, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def actualizar_episodios_politica(
    chat_id: str,
    candidates: list[dict],
    evaluated_entity_ids: list[str],
    allow_new: bool = True,
) -> dict:
    if not isinstance(candidates, list):
        return {"status": "INVALID_CANDIDATES"}
    if not isinstance(evaluated_entity_ids, list):
        return {"status": "INVALID_EVALUATED_ENTITIES"}

    user_ref = db.collection("usuarios").document(str(chat_id))
    collection = user_ref.collection(COLLECTION)
    now = _now()

    active_keys = set()
    new_candidates = []
    suppressed = []
    resolved = []

    for candidate in candidates:
        entity_id = candidate.get("entity_id")
        policy_id = candidate.get("policy_id")
        if not entity_id:
            continue
        if not policy_id:
            continue

        key = _episode_key(candidate)
        active_keys.add(key)

        ref = collection.document(key)
        snap = ref.get()
        existing = snap.to_dict() if snap.exists else None

        if existing and existing.get("active") is True:
            ref.set(
                {"last_seen_at": now, "last_value": candidate.get("value"), "last_unit": candidate.get("unit")},
                merge=True,
            )
            suppressed.append({
                "episode_key": key,
                "entity_id": entity_id,
                "policy_id": policy_id,
                "reason": "ALREADY_ACTIVE",
            })
            continue

        if existing and existing.get("active") is False:
            resolved_at = _parse_iso(existing.get("resolved_at"))
            now_parsed = _parse_iso(now)

            if (
                resolved_at is not None
                and now_parsed is not None
                and (now_parsed - resolved_at).total_seconds() < POLICY_EPISODE_RENOTIFY_COOLDOWN_SECONDS
            ):
                ref.set(
                    {
                        "last_seen_at": now,
                        "last_value": candidate.get("value"),
                        "last_unit": candidate.get("unit"),
                    },
                    merge=True,
                )
                suppressed.append({
                    "episode_key": key,
                    "entity_id": entity_id,
                    "policy_id": policy_id,
                    "reason": "RENOTIFY_COOLDOWN",
                })
                continue

        if not allow_new:
            continue

        previous_count = 0
        if existing:
            previous_count = int(existing.get("episode_count", 0))

        data = {
            "episode_key": key,
            "entity_id": entity_id,
            "semantic_name": candidate.get("semantic_name"),
            "policy_id": policy_id,
            "classification": candidate.get("classification"),
            "route": candidate.get("route"),
            "active": True,
            "first_seen_at": now,
            "last_seen_at": now,
            "resolved_at": None,
            "last_value": candidate.get("value"),
            "last_unit": candidate.get("unit"),
            "episode_count": previous_count + 1,
        }

        ref.set(data, merge=True)
        new_candidates.append({**candidate, "episode_key": key})

    evaluated = set(evaluated_entity_ids)

    for doc in collection.stream():
        data = doc.to_dict() or {}
        if data.get("active") is not True:
            continue

        entity_id = data.get("entity_id")
        if entity_id not in evaluated:
            continue
        if doc.id in active_keys:
            continue

        doc.reference.set({"active": False, "resolved_at": now, "last_seen_at": now}, merge=True)
        resolved.append({"episode_key": doc.id, "entity_id": entity_id, "policy_id": data.get("policy_id")})

    return {
        "status": "SUCCESS",
        "new_count": len(new_candidates),
        "suppressed_count": len(suppressed),
        "resolved_count": len(resolved),
        "new_candidates": new_candidates,
        "suppressed": suppressed,
        "resolved": resolved,
    }


def obtener_episodios_activos(chat_id: str) -> dict:
    collection = db.collection("usuarios").document(str(chat_id)).collection(COLLECTION)

    episodes = []
    for doc in collection.stream():
        data = doc.to_dict() or {}
        if data.get("active") is not True:
            continue
        episodes.append({**data, "episode_key": doc.id})

    return {"status": "SUCCESS", "count": len(episodes), "episodes": episodes}
