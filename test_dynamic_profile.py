import json

from semantic import (
    _normalizar_entidad_contexto
)

from signals import (
    detectar_senales
)


# =========================================================
# SIMULAR ENTIDAD NUEVA DE HOME ASSISTANT
# =========================================================

entidad = {
    "entity_id": (
        "binary_sensor."
        "fuga_agua_cocina"
    ),

    "nombre": (
        "Detector desconocido cocina"
    ),

    "domain": (
        "binary_sensor"
    ),

    "device_class": (
        "moisture"
    ),

    "state_class": None,

    "state": "off",

    "unit": None,

    "available": True,

    "last_changed": (
        "2026-08-26T10:00:00+00:00"
    ),

    "last_updated": (
        "2026-08-26T10:00:00+00:00"
    ),
}


normalizado = (
    _normalizar_entidad_contexto(
        entidad
    )
)


print(
    "\n=== OBSERVACIÓN NORMALIZADA ==="
)

print(
    json.dumps(
        normalizado,
        ensure_ascii=False,
        indent=2
    )
)


# =========================================================
# SIMULAR ESTADO LOCAL DEL EDGE AGENT
# =========================================================

estado_actual = {

    entidad["entity_id"]: {

        "capability": (
            normalizado.get(
                "capability"
            )
        ),

        "category": (
            normalizado.get(
                "category"
            )
        ),

        "value": (
            normalizado.get(
                "value"
            )
        ),

        "unit": (
            normalizado.get(
                "unit"
            )
        ),

        "area_id": (
            "cocina"
        ),

        "area_name": (
            "Cocina"
        ),

        "device_id": (
            "fake-device-001"
        ),

        "device_name": (
            "Detector de agua"
        ),

        "timestamp": (
            normalizado.get(
                "last_updated"
            )
        ),

        "state_changed_at": (
            normalizado.get(
                "last_changed"
            )
        ),

        "semantic_source": (
            normalizado.get(
                "semantic_source"
            )
        ),

        "profile_id": (
            normalizado.get(
                "profile_id"
            )
        ),

        "policy": (
            normalizado.get(
                "policy"
            )
        ),
    }
}


historial = {}


# =========================================================
# DETECTAR SEÑALES
# =========================================================

señales = detectar_senales(
    estado_actual=estado_actual,
    historial=historial
)


print(
    "\n=== SEÑALES ==="
)

print(
    json.dumps(
        señales,
        ensure_ascii=False,
        indent=2
    )
)
