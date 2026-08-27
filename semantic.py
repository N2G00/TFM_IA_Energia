from device_profiles import (
    resolver_perfil_entidad,
    aplicar_transformacion,
)


MAPA_DEVICE_CLASS = {
    "temperature": "temperature",
    "humidity": "humidity",
    "carbon_dioxide": "co2",
    "pm25": "pm25",
    "illuminance": "illuminance",
    "power": "power",
    "energy": "energy",
    "current": "current",
    "voltage": "voltage",
    "battery": "battery",
    "occupancy": "occupancy",
    "motion": "occupancy",
    "presence": "occupancy",
}


CATEGORY_BY_CAPABILITY = {
    "temperature": "environment",
    "humidity": "environment",
    "co2": "environment",
    "pm25": "environment",
    "illuminance": "environment",
    "gas_concentration": "environment",
    "power": "energy",
    "energy": "energy",
    "current": "energy",
    "voltage": "energy",
    "battery": "state",
    "occupancy": "presence",
    "switch_state": "control",
    "light_state": "control",
    "climate": "control",
    "fan_state": "control",
    "cover_state": "control",
    "lock_state": "control",
}


VALUE_TYPE_BY_CAPABILITY = {
    "temperature": "numeric",
    "humidity": "numeric",
    "co2": "numeric",
    "pm25": "numeric",
    "illuminance": "numeric",
    "gas_concentration": "numeric",
    "power": "numeric",
    "energy": "numeric",
    "current": "numeric",
    "voltage": "numeric",
    "battery": "numeric",
    "occupancy": "boolean",
    "switch_state": "boolean",
    "light_state": "boolean",
    "fan_state": "boolean",
    "climate": "string",
    "cover_state": "string",
    "lock_state": "string",
}


def _normalizar_entidad_contexto(
    entity: dict
) -> dict:

    domain = entity.get(
        "domain"
    )

    device_class = entity.get(
        "device_class"
    )

    unit = entity.get(
        "unit"
    )

    state = entity.get(
        "state"
    )

    capability = None
    category = None
    value_type = None

    policy = None
    detection = None
    profile_id = None

    semantic_source = (
        "unknown"
    )

    value = state

    if (
        device_class
        in MAPA_DEVICE_CLASS
    ):

        capability = (
            MAPA_DEVICE_CLASS[
                device_class
            ]
        )

        category = (
            CATEGORY_BY_CAPABILITY.get(
                capability
            )
        )

        value_type = (
            VALUE_TYPE_BY_CAPABILITY.get(
                capability
            )
        )

        semantic_source = (
            "builtin"
        )

    if capability is None:

        perfil = (
            resolver_perfil_entidad(
                entity
            )
        )

        if perfil:

            semantic = perfil.get(
                "semantic",
                {}
            )

            capability = (
                semantic.get(
                    "capability"
                )
            )

            category = (
                semantic.get(
                    "category"
                )
            )

            value_type = (
                semantic.get(
                    "value_type"
                )
            )

            policy = perfil.get(
                "policy"
            )

            detection = perfil.get(
                "detection"
            )

            profile_id = (
                perfil.get(
                    "profile_id"
                )
            )

            semantic_source = (
                perfil.get(
                    "source",
                    "profile"
                )
            )

            value = (
                aplicar_transformacion(
                    perfil,
                    state
                )
            )

    if capability is None:

        if unit == "W":

            capability = (
                "power"
            )

        elif unit in {
            "kWh",
            "Wh",
        }:

            capability = (
                "energy"
            )

        elif unit in {
            "lx",
            "lux",
        }:

            capability = (
                "illuminance"
            )

        elif unit == "ppm":

            capability = (
                "gas_concentration"
            )

        if capability:

            category = (
                CATEGORY_BY_CAPABILITY.get(
                    capability
                )
            )

            value_type = (
                VALUE_TYPE_BY_CAPABILITY.get(
                    capability
                )
            )

            semantic_source = (
                "unit_fallback"
            )

    if capability is None:

        if domain == "switch":

            capability = (
                "switch_state"
            )

        elif domain == "light":

            capability = (
                "light_state"
            )

        elif domain == "climate":

            capability = (
                "climate"
            )

        elif domain == "fan":

            capability = (
                "fan_state"
            )

        elif domain == "cover":

            capability = (
                "cover_state"
            )

        elif domain == "lock":

            capability = (
                "lock_state"
            )

        if capability:

            category = (
                CATEGORY_BY_CAPABILITY.get(
                    capability
                )
            )

            value_type = (
                VALUE_TYPE_BY_CAPABILITY.get(
                    capability
                )
            )

            semantic_source = (
                "domain_fallback"
            )

    if profile_id is None:

        if value_type == "boolean":

            value = (
                state == "on"
            )

        elif value_type == "numeric":

            try:

                value = float(
                    state
                )

            except (
                ValueError,
                TypeError
            ):

                value = state

        else:

            value = state

    return {
        "capability": (
            capability
            or "unknown"
        ),

        "category": category,

        "value_type": value_type,

        "value": value,

        "unit": unit,

        "entity_id": (
            entity.get(
                "entity_id"
            )
        ),

        "entity_name": (
            entity.get(
                "nombre"
            )
        ),

        "available": (
            entity.get(
                "available"
            )
        ),

        "last_changed": (
            entity.get(
                "last_changed"
            )
        ),

        "last_updated": (
            entity.get(
                "last_updated"
            )
        ),

        "semantic_source": (
            semantic_source
        ),

        "profile_id": (
            profile_id
        ),

        "policy": (
            policy
        ),

        "detection": (
            detection
        ),

        "source": {
            "domain": domain,

            "device_class": (
                device_class
            ),

            "state_class": (
                entity.get(
                    "state_class"
                )
            ),
        },
    }