"""
Per-user household profile: occupants, pets, vacation mode, free-form
notes. This is deliberately small and unopinionated - it exists so
the LLM reasoning layer (Scene Sentinel, energy signal reasoning,
electricity bill feedback) can calibrate urgency and advice against
the household's actual situation instead of guessing, e.g.:

- motion detected + vacation_mode=True -> treat as more urgent
- motion detected + has_pets=True -> a pet is a plausible explanation,
  so don't default to alarm

Nothing here decides urgency itself - it only supplies verified
context. The interpretation still happens in the LLM prompts.
"""

from datetime import datetime, timezone

from app_config import db

DEFAULT_PROFILE = {
    "name": None,
    "age": None,
    "occupants": None,
    "has_pets": None,
    "pet_types": [],
    "vacation_mode": False,
    "vacation_until": None,
    # None = unknown/not applicable. Only meaningful while vacation_mode
    # is True: True means the pet is traveling with the resident (nobody
    # should be home), False means the pet stayed home (a presence
    # detection is still plausibly just the pet).
    "pet_with_user": None,
    "notes": None,
}

ACTUALIZABLES = {
    "name", "age", "occupants", "has_pets", "pet_types",
    "vacation_mode", "vacation_until", "pet_with_user", "notes",
}


def obtener_perfil_hogar(chat_id: str) -> dict:
    if not chat_id:
        return {"status": "MISSING_CHAT_ID"}

    doc = db.collection("usuarios").document(str(chat_id)).get()
    if not doc.exists:
        return {"status": "USER_NOT_FOUND"}

    data = doc.to_dict() or {}
    perfil = data.get("household_profile") or {}

    return {"status": "SUCCESS", "household_profile": {**DEFAULT_PROFILE, **perfil}}


def actualizar_perfil_hogar(chat_id: str, **campos) -> dict:
    if not chat_id:
        return {"status": "MISSING_CHAT_ID"}

    cambios = {campo: valor for campo, valor in campos.items() if campo in ACTUALIZABLES and valor is not None}
    if not cambios:
        return {"status": "NO_CHANGES"}

    if "name" in cambios and (not isinstance(cambios["name"], str) or not cambios["name"].strip()):
        return {"status": "INVALID_NAME"}

    if "age" in cambios:
        try:
            age = int(cambios["age"])
            if not 0 < age < 120:
                raise ValueError
            cambios["age"] = age
        except (TypeError, ValueError):
            return {"status": "INVALID_AGE"}

    if "occupants" in cambios:
        try:
            occupants = int(cambios["occupants"])
            if occupants < 0:
                raise ValueError
            cambios["occupants"] = occupants
        except (TypeError, ValueError):
            return {"status": "INVALID_OCCUPANTS"}

    if "pet_types" in cambios and not isinstance(cambios["pet_types"], list):
        return {"status": "INVALID_PET_TYPES"}

    if "vacation_mode" in cambios and not isinstance(cambios["vacation_mode"], bool):
        return {"status": "INVALID_VACATION_MODE"}

    if "pet_with_user" in cambios and not isinstance(cambios["pet_with_user"], bool):
        return {"status": "INVALID_PET_WITH_USER"}

    user_ref = db.collection("usuarios").document(str(chat_id))
    if not user_ref.get().exists:
        return {"status": "USER_NOT_FOUND"}

    cambios["updated_at"] = datetime.now(timezone.utc).isoformat()
    user_ref.set({"household_profile": cambios}, merge=True)

    return {
        "status": "SUCCESS",
        "updated_fields": sorted(cambios.keys() - {"updated_at"}),
    }
