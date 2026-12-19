from device_profiles import resolver_perfil_entidad, aplicar_transformacion, derive_monitoring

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

MAPA_BINARY_DEVICE_CLASS = {
    "moisture": "water_leak",
    "smoke": "smoke",
    "gas": "gas_alarm",
    "carbon_monoxide": "carbon_monoxide_alarm",
    "door": "door_open",
    "window": "window_open",
    "opening": "opening",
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
    "water_leak": "safety",
    "smoke": "safety",
    "gas_alarm": "safety",
    "carbon_monoxide_alarm": "safety",
    "door_open": "access",
    "window_open": "access",
    "opening": "access",
    "switch_state": "control",
    "light_state": "control",
    "climate": "control",
    "fan_state": "control",
    "cover_state": "control",
    "lock_state": "control",
}

ROLES_BY_CAPABILITY = {
    "temperature": ["comfort", "environmental quality", "energy"],
    "humidity": ["comfort", "environmental quality"],
    "co2": ["health and wellbeing", "environmental quality"],
    "pm25": ["health and wellbeing", "environmental quality"],
    "illuminance": ["comfort", "energy"],
    "gas_concentration": ["safety", "health and wellbeing"],
    "power": ["energy", "appliance operation"],
    "energy": ["energy"],
    "current": ["energy"],
    "voltage": ["energy", "safety"],
    "battery": ["maintenance"],
    "occupancy": ["occupancy or activity", "security", "automation context"],
    "water_leak": ["safety", "maintenance"],
    "smoke": ["safety"],
    "gas_alarm": ["safety"],
    "carbon_monoxide_alarm": ["safety", "health and wellbeing"],
    "door_open": ["security", "access"],
    "window_open": ["security", "access", "energy"],
    "opening": ["access"],
    "switch_state": ["appliance operation", "energy"],
    "light_state": ["comfort", "energy"],
    "climate": ["comfort", "energy", "appliance operation"],
    "fan_state": ["comfort", "appliance operation"],
    "cover_state": ["comfort", "security"],
    "lock_state": ["security"],
}

DEFAULT_SAFETY = {"semantics": "none", "requires_trusted_policy": False}

SEMANTIC_NAME_BY_CAPABILITY = {
    "co2": "carbon dioxide concentration",
    "pm25": "pm2.5 concentration",
    "co": "carbon monoxide concentration",
}

def _semantic_name_por_defecto(capability):
    if not capability:
        return None
    return SEMANTIC_NAME_BY_CAPABILITY.get(capability, capability.replace("_", " "))

SAFETY_BY_CAPABILITY = {
    "temperature": {"semantics": "measurement", "requires_trusted_policy": True},
    "humidity": {"semantics": "measurement", "requires_trusted_policy": True},
    "co2": {"semantics": "measurement", "requires_trusted_policy": True},
    "pm25": {"semantics": "measurement", "requires_trusted_policy": True},
    "gas_concentration": {"semantics": "measurement", "requires_trusted_policy": True},
    "voltage": {"semantics": "measurement", "requires_trusted_policy": True},
    "water_leak": {"semantics": "explicit_alarm", "requires_trusted_policy": False},
    "smoke": {"semantics": "explicit_alarm", "requires_trusted_policy": False},
    "gas_alarm": {"semantics": "explicit_alarm", "requires_trusted_policy": False},
    "carbon_monoxide_alarm": {"semantics": "explicit_alarm", "requires_trusted_policy": False},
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
    "water_leak": "boolean",
    "smoke": "boolean",
    "gas_alarm": "boolean",
    "carbon_monoxide_alarm": "boolean",
    "door_open": "boolean",
    "window_open": "boolean",
    "opening": "boolean",
    "switch_state": "boolean",
    "light_state": "boolean",
    "fan_state": "boolean",
    "climate": "string",
    "cover_state": "string",
    "lock_state": "string",
}

def _normalizar_entidad_contexto(entity: dict) -> dict:
    domain = entity.get("domain")
    device_class = entity.get("device_class")
    unit = entity.get("unit")
    state = entity.get("state")
    attributes = entity.get("attributes", {})

    capability = None
    category = None
    value_type = None
    policy = None
    detection = None
    profile_id = None
    semantic_source = "unknown"
    value = state
    roles = None
    safety = None
    semantic_name = None
    confidence = None

    if domain == "binary_sensor" and device_class in MAPA_BINARY_DEVICE_CLASS:
        capability = MAPA_BINARY_DEVICE_CLASS[device_class]
        category = CATEGORY_BY_CAPABILITY.get(capability)
        value_type = VALUE_TYPE_BY_CAPABILITY.get(capability)
        semantic_source = "builtin"
    elif device_class in MAPA_DEVICE_CLASS:
        capability = MAPA_DEVICE_CLASS[device_class]
        category = CATEGORY_BY_CAPABILITY.get(capability)
        value_type = VALUE_TYPE_BY_CAPABILITY.get(capability)
        semantic_source = "builtin"

    if capability is None:
        perfil = resolver_perfil_entidad(entity)
        if perfil:
            semantic = perfil.get("semantic", {})
            capability = semantic.get("capability")
            category = semantic.get("category")
            value_type = semantic.get("value_type")
            policy = perfil.get("policy")
            detection = perfil.get("detection")
            profile_id = perfil.get("profile_id")
            semantic_source = perfil.get("source", "profile")
            roles = semantic.get("roles", [])
            safety = semantic.get("safety")
            semantic_name = semantic.get("semantic_name")
            confidence = perfil.get("confidence")
            value = aplicar_transformacion(perfil, state)

    if capability is None:
        if unit == "W":
            capability = "power"
        elif unit in {"kWh", "Wh"}:
            capability = "energy"
        elif unit in {"lx", "lux"}:
            capability = "illuminance"
        elif unit == "ppm":
            capability = "gas_concentration"
        if capability:
            category = CATEGORY_BY_CAPABILITY.get(capability)
            value_type = VALUE_TYPE_BY_CAPABILITY.get(capability)
            semantic_source = "unit_fallback"

    if capability is None:
        if domain == "switch":
            capability = "switch_state"
        elif domain == "light":
            capability = "light_state"
        elif domain == "climate":
            capability = "climate"
        elif domain == "fan":
            capability = "fan_state"
        elif domain == "cover":
            capability = "cover_state"
        elif domain == "lock":
            capability = "lock_state"
        if capability:
            category = CATEGORY_BY_CAPABILITY.get(capability)
            value_type = VALUE_TYPE_BY_CAPABILITY.get(capability)
            semantic_source = "domain_fallback"

    if profile_id is None:
        if value_type == "boolean":
            value = state == "on"
        elif value_type == "numeric":
            try:
                value = float(state)
            except (ValueError, TypeError):
                value = state
        else:
            value = state

    if roles is None:
        roles = ROLES_BY_CAPABILITY.get(capability, [])

    if not safety:
        safety = SAFETY_BY_CAPABILITY.get(capability, DEFAULT_SAFETY)

    monitoring = derive_monitoring(detection, category, value_type)

    if not semantic_name:
        semantic_name = _semantic_name_por_defecto(capability)

    if confidence is None:
        confidence = 1.0 if semantic_source == "builtin" else 0.6

    return {
        "capability": capability or "unknown",
        "category": category,
        "value_type": value_type,
        "value": value,
        "unit": unit,
        "semantic_name": semantic_name,
        "roles": roles,
        "safety": safety,
        "monitoring": monitoring,
        "confidence": confidence,
        "entity_id": entity.get("entity_id"),
        "entity_name": entity.get("nombre"),
        "available": entity.get("available"),
        "last_changed": entity.get("last_changed"),
        "last_updated": entity.get("last_updated"),
        "attributes": attributes,
        "semantic_source": semantic_source,
        "profile_id": profile_id,
        "policy": policy,
        "detection": detection,
        "source": {
            "domain": domain,
            "device_class": device_class,
            "state_class": entity.get("state_class"),
        },
    }
