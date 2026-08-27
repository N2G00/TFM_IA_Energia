from datetime import datetime, timezone, timedelta
from statistics import median
from policy_engine import evaluar_regla


NO_OCCUPANCY_MINUTES = 5
ACTIVE_POWER_W = 5.0

CO2_HIGH_PPM = 1000.0
CO2_HIGH_MIN_SAMPLES = 3
CO2_HIGH_MIN_SPAN_SECONDS = 20
CO2_HISTORY_WINDOW_MINUTES = 5

CO2_RISING_DELTA_PPM = 150.0
CO2_RISING_WINDOW_MINUTES = 15
CO2_RISING_MIN_SAMPLES = 5
CO2_RISING_MIN_SPAN_SECONDS = 180

TEMPERATURE_HIGH_C = 28.0
TEMPERATURE_MIN_SAMPLES = 3
TEMPERATURE_MIN_SPAN_SECONDS = 60
TEMPERATURE_WINDOW_MINUTES = 10

PM25_HIGH = 35.0
PM25_MIN_SAMPLES = 3
PM25_MIN_SPAN_SECONDS = 60
PM25_WINDOW_MINUTES = 10

LOW_ILLUMINANCE_LX = 10.0


def _parse_timestamp(value):

    if not value:
        return None

    try:

        if value.endswith("Z"):
            value = value[:-1] + "+00:00"

        dt = datetime.fromisoformat(
            value
        )

        if dt.tzinfo is None:
            dt = dt.replace(
                tzinfo=timezone.utc
            )

        return dt.astimezone(
            timezone.utc
        )

    except (
        ValueError,
        TypeError,
        AttributeError
    ):
        return None


def _ahora_utc():
    return datetime.now(
        timezone.utc
    )


def _numero(value):

    try:
        return float(value)

    except (
        TypeError,
        ValueError
    ):
        return None


def _area_key(data: dict):

    return (
        data.get("area_id")
        or data.get("area_name")
    )


def _assessment(
    severity="low",
    confidence=1.0,
    persistence="current",
    energy_impact="none",
    comfort_impact="none",
    user_relevance="low",
):

    try:
        confidence = float(
            confidence
        )

    except (
        TypeError,
        ValueError
    ):
        confidence = 0.5

    confidence = max(
        0.0,
        min(
            confidence,
            1.0
        )
    )

    return {
        "severity": severity,
        "confidence": round(
            confidence,
            2
        ),
        "persistence": persistence,
        "energy_impact": energy_impact,
        "comfort_impact": comfort_impact,
        "user_relevance": user_relevance,
    }

def _normalizar_assessment(
    assessment
):

    if not isinstance(
        assessment,
        dict
    ):
        assessment = {}

    return _assessment(
        severity=assessment.get(
            "severity",
            "low"
        ),
        confidence=assessment.get(
            "confidence",
            0.5
        ),
        persistence=assessment.get(
            "persistence",
            "current"
        ),
        energy_impact=assessment.get(
            "energy_impact",
            "none"
        ),
        comfort_impact=assessment.get(
            "comfort_impact",
            "none"
        ),
        user_relevance=assessment.get(
            "user_relevance",
            "low"
        ),
    )

def _assessment_from_policy(
    policy: dict
):

    priority = str(
        policy.get(
            "priority",
            "normal"
        )
    ).lower()

    severity = {
        "critical": "critical",
        "high": "high",
        "normal": "medium",
        "low": "low",
    }.get(
        priority,
        "medium"
    )

    confidence = _numero(
        policy.get(
            "confidence"
        )
    )

    if confidence is None:
        confidence = 0.9

    return _assessment(
        severity=severity,
        confidence=confidence,
        persistence=(
            "immediate"
            if policy.get("type")
            == "immediate"
            else "contextual"
        ),
        energy_impact=policy.get(
            "energy_impact",
            "unknown"
        ),
        comfort_impact=policy.get(
            "comfort_impact",
            "unknown"
        ),
        user_relevance=policy.get(
            "user_relevance",
            (
                "high"
                if priority in {
                    "critical",
                    "high"
                }
                else "medium"
            )
        ),
    )


def _crear_senal(
    signal_type: str,
    area_id=None,
    area_name=None,
    entity_id=None,
    device_id=None,
    device_name=None,
    facts=None,
    assessment=None,
):

    area_key = (
        area_id
        or area_name
        or "sin_area"
    )

    subject = (
        entity_id
        or device_id
        or area_key
    )

    signal_id = (
        f"{signal_type}:"
        f"{area_key}:"
        f"{subject}"
    )

    return {
        "signal_id": signal_id,
        "type": signal_type,

        "area": {
            "id": area_id,
            "name": area_name,
        },

        "device": {
            "id": device_id,
            "name": device_name,
        },

        "entity_id": entity_id,

        "facts": facts or {},

        "assessment": _normalizar_assessment(
            assessment
        ),

    }


def _muestras_numericas_recientes(
    historial,
    entity_id: str,
    capability: str,
    minutos: float,
    ahora
):

    limite = (
        ahora
        - timedelta(
            minutes=minutos
        )
    )

    resultado = []

    for muestra in historial.get(
        entity_id,
        []
    ):

        if (
            muestra.get(
                "capability"
            )
            != capability
        ):
            continue

        timestamp = _parse_timestamp(
            muestra.get(
                "timestamp"
            )
        )

        if not timestamp:
            continue

        if timestamp < limite:
            continue

        value = _numero(
            muestra.get(
                "value"
            )
        )

        if value is None:
            continue

        resultado.append(
            (
                timestamp,
                value
            )
        )

    resultado.sort(
        key=lambda item: item[0]
    )

    return resultado


def _persistente_por_encima(
    historial,
    entity_id: str,
    capability: str,
    threshold: float,
    window_minutes: float,
    min_samples: int,
    min_span_seconds: int,
    ahora,
):

    muestras = (
        _muestras_numericas_recientes(
            historial=historial,
            entity_id=entity_id,
            capability=capability,
            minutos=window_minutes,
            ahora=ahora,
        )
    )

    if len(
        muestras
    ) < min_samples:
        return False

    ultimas = muestras[
        -min_samples:
    ]

    span = (
        ultimas[-1][0]
        - ultimas[0][0]
    ).total_seconds()

    if span < min_span_seconds:
        return False

    valores = [
        value
        for _, value
        in ultimas
    ]

    return all(
        value >= threshold
        for value in valores
    )


def _calcular_tendencia(
    historial,
    entity_id: str,
    capability: str,
    window_minutes: float,
    min_samples: int,
    min_span_seconds: int,
    ahora,
):

    muestras = (
        _muestras_numericas_recientes(
            historial=historial,
            entity_id=entity_id,
            capability=capability,
            minutos=window_minutes,
            ahora=ahora,
        )
    )

    if len(
        muestras
    ) < min_samples:
        return None

    span_seconds = (
        muestras[-1][0]
        - muestras[0][0]
    ).total_seconds()

    if (
        span_seconds
        < min_span_seconds
    ):
        return None

    cantidad = min(
        3,
        max(
            1,
            len(muestras) // 3
        )
    )

    primeros = [
        value
        for _, value
        in muestras[:cantidad]
    ]

    ultimos = [
        value
        for _, value
        in muestras[-cantidad:]
    ]

    inicio = median(
        primeros
    )

    fin = median(
        ultimos
    )

    return {
        "start": inicio,
        "current": fin,
        "delta": fin - inicio,
        "minutes": (
            span_seconds / 60
        ),
        "samples": len(
            muestras
        ),
    }


def _detectar_ocupacion(
    estado_actual: dict,
    ahora
):

    por_area = {}

    for entity_id, obs in (
        estado_actual.items()
    ):

        if (
            obs.get(
                "capability"
            )
            != "occupancy"
        ):
            continue

        area_key = _area_key(
            obs
        )

        if not area_key:
            continue

        por_area.setdefault(
            area_key,
            []
        ).append(
            (
                entity_id,
                obs
            )
        )

    señales = []

    for area_key, sensores in (
        por_area.items()
    ):

        area_id = (
            sensores[0][1].get(
                "area_id"
            )
        )

        area_name = (
            sensores[0][1].get(
                "area_name"
            )
        )

        activos = [
            item
            for item in sensores
            if item[1].get(
                "value"
            ) is True
        ]

        if activos:

            señales.append(
                _crear_senal(
                    signal_type=(
                        "OCCUPANCY_ACTIVE"
                    ),
                    area_id=area_id,
                    area_name=area_name,
                    facts={
                        "active_sensors":
                            len(activos),

                        "total_sensors":
                            len(sensores),
                    },
                    assessment=_assessment(
                        severity="low",
                        confidence=0.95,
                        persistence="current",
                        energy_impact="none",
                        comfort_impact="none",
                        user_relevance="low",
                    ),
                )
            )

            continue

        timestamps = []

        for _, obs in sensores:

            timestamp = (
                _parse_timestamp(
                    obs.get(
                        "state_changed_at"
                    )
                    or obs.get(
                        "timestamp"
                    )
                )
            )

            if timestamp:
                timestamps.append(
                    timestamp
                )

        if not timestamps:
            continue

        inicio_ausencia = max(
            timestamps
        )

        minutos_ausencia = (
            (
                ahora
                - inicio_ausencia
            ).total_seconds()
            / 60
        )

        if (
            minutos_ausencia
            < NO_OCCUPANCY_MINUTES
        ):
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    "NO_RECENT_OCCUPANCY"
                ),
                area_id=area_id,
                area_name=area_name,
                facts={
                    "absence_minutes":
                        round(
                            minutos_ausencia,
                            1
                        ),

                    "sensors":
                        len(sensores),
                },
                assessment=_assessment(
                    severity="low",
                    confidence=0.9,
                    persistence="sustained",
                    energy_impact="none",
                    comfort_impact="none",
                    user_relevance="low",
                ),
            )
        )

    return señales


def _detectar_cargas_activas(
    estado_actual: dict
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        if (
            obs.get(
                "capability"
            )
            != "power"
        ):
            continue

        power = _numero(
            obs.get(
                "value"
            )
        )

        if (
            power is None
            or power
            < ACTIVE_POWER_W
        ):
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    "ACTIVE_LOAD"
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts={
                    "power_w": round(
                        power,
                        2
                    )
                },
                assessment=_assessment(
                    severity="low",
                    confidence=0.98,
                    persistence="current",
                    energy_impact="low",
                    comfort_impact="none",
                    user_relevance="low",
                ),
            )
        )

    return señales


def _detectar_co2_elevado(
    estado_actual,
    historial,
    ahora
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        if (
            obs.get(
                "capability"
            )
            != "co2"
        ):
            continue

        actual = _numero(
            obs.get(
                "value"
            )
        )

        if (
            actual is None
            or actual
            < CO2_HIGH_PPM
        ):
            continue

        confirmado = (
            _persistente_por_encima(
                historial=historial,
                entity_id=entity_id,
                capability="co2",
                threshold=CO2_HIGH_PPM,
                window_minutes=(
                    CO2_HISTORY_WINDOW_MINUTES
                ),
                min_samples=(
                    CO2_HIGH_MIN_SAMPLES
                ),
                min_span_seconds=(
                    CO2_HIGH_MIN_SPAN_SECONDS
                ),
                ahora=ahora,
            )
        )

        if not confirmado:
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    "CO2_ELEVATED"
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts={
                    "co2_ppm": round(
                        actual,
                        1
                    ),

                    "threshold_ppm":
                        CO2_HIGH_PPM,
                },
                assessment=_assessment(
                    severity="medium",
                    confidence=0.95,
                    persistence="sustained",
                    energy_impact="none",
                    comfort_impact="high",
                    user_relevance="high",
                ),
            )
        )

    return señales


def _detectar_co2_rising(
    estado_actual,
    historial,
    ahora
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        if (
            obs.get(
                "capability"
            )
            != "co2"
        ):
            continue

        tendencia = (
            _calcular_tendencia(
                historial=historial,
                entity_id=entity_id,
                capability="co2",
                window_minutes=(
                    CO2_RISING_WINDOW_MINUTES
                ),
                min_samples=(
                    CO2_RISING_MIN_SAMPLES
                ),
                min_span_seconds=(
                    CO2_RISING_MIN_SPAN_SECONDS
                ),
                ahora=ahora,
            )
        )

        if not tendencia:
            continue

        if (
            tendencia["delta"]
            < CO2_RISING_DELTA_PPM
        ):
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    "CO2_RISING"
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts={
                    "start_ppm": round(
                        tendencia["start"],
                        1
                    ),

                    "current_ppm": round(
                        tendencia["current"],
                        1
                    ),

                    "delta_ppm": round(
                        tendencia["delta"],
                        1
                    ),

                    "minutes": round(
                        tendencia["minutes"],
                        1
                    ),

                    "samples":
                        tendencia["samples"],
                },
                assessment=_assessment(
                    severity="medium",
                    confidence=0.85,
                    persistence="trend",
                    energy_impact="none",
                    comfort_impact="medium",
                    user_relevance="medium",
                ),
            )
        )

    return señales


def _detectar_temperatura_alta(
    estado_actual,
    historial,
    ahora
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        if (
            obs.get(
                "capability"
            )
            != "temperature"
        ):
            continue

        actual = _numero(
            obs.get(
                "value"
            )
        )

        if (
            actual is None
            or actual
            < TEMPERATURE_HIGH_C
        ):
            continue

        confirmado = (
            _persistente_por_encima(
                historial=historial,
                entity_id=entity_id,
                capability="temperature",
                threshold=(
                    TEMPERATURE_HIGH_C
                ),
                window_minutes=(
                    TEMPERATURE_WINDOW_MINUTES
                ),
                min_samples=(
                    TEMPERATURE_MIN_SAMPLES
                ),
                min_span_seconds=(
                    TEMPERATURE_MIN_SPAN_SECONDS
                ),
                ahora=ahora,
            )
        )

        if not confirmado:
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    "TEMPERATURE_HIGH"
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts={
                    "temperature_c": round(
                        actual,
                        2
                    ),

                    "threshold_c":
                        TEMPERATURE_HIGH_C,
                },
                assessment=_assessment(
                    severity="medium",
                    confidence=0.9,
                    persistence="sustained",
                    energy_impact="low",
                    comfort_impact="high",
                    user_relevance="medium",
                ),
            )
        )

    return señales


def _detectar_pm25_elevado(
    estado_actual,
    historial,
    ahora
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        if (
            obs.get(
                "capability"
            )
            != "pm25"
        ):
            continue

        actual = _numero(
            obs.get(
                "value"
            )
        )

        if (
            actual is None
            or actual
            < PM25_HIGH
        ):
            continue

        confirmado = (
            _persistente_por_encima(
                historial=historial,
                entity_id=entity_id,
                capability="pm25",
                threshold=PM25_HIGH,
                window_minutes=(
                    PM25_WINDOW_MINUTES
                ),
                min_samples=(
                    PM25_MIN_SAMPLES
                ),
                min_span_seconds=(
                    PM25_MIN_SPAN_SECONDS
                ),
                ahora=ahora,
            )
        )

        if not confirmado:
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    "PM25_ELEVATED"
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts={
                    "pm25": round(
                        actual,
                        1
                    ),

                    "threshold":
                        PM25_HIGH,
                },
                assessment=_assessment(
                    severity="high",
                    confidence=0.95,
                    persistence="sustained",
                    energy_impact="none",
                    comfort_impact="high",
                    user_relevance="high",
                ),
            )
        )

    return señales


def _detectar_iluminancia_baja(
    estado_actual
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        if (
            obs.get(
                "capability"
            )
            != "illuminance"
        ):
            continue

        actual = _numero(
            obs.get(
                "value"
            )
        )

        if (
            actual is None
            or actual
            > LOW_ILLUMINANCE_LX
        ):
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    "LOW_ILLUMINANCE"
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts={
                    "illuminance_lx":
                        round(
                            actual,
                            1
                        )
                },
                assessment=_assessment(
                    severity="low",
                    confidence=0.95,
                    persistence="current",
                    energy_impact="none",
                    comfort_impact="low",
                    user_relevance="low",
                ),
            )
        )

    return señales


def _correlacionar_carga_sin_ocupacion(
    señales
):

    ausencia_por_area = {}
    cargas = []

    for signal in señales:

        signal_type = signal.get(
            "type"
        )

        area = (
            signal.get(
                "area"
            )
            or {}
        )

        area_key = (
            area.get("id")
            or area.get("name")
        )

        if not area_key:
            continue

        if (
            signal_type
            == "NO_RECENT_OCCUPANCY"
        ):

            ausencia_por_area[
                area_key
            ] = signal

        elif (
            signal_type
            == "ACTIVE_LOAD"
        ):

            cargas.append(
                signal
            )

    resultado = []

    for carga in cargas:

        area = (
            carga.get(
                "area"
            )
            or {}
        )

        area_key = (
            area.get("id")
            or area.get("name")
        )

        ausencia = (
            ausencia_por_area.get(
                area_key
            )
        )

        if not ausencia:
            continue

        power_w = (
            carga.get(
                "facts",
                {}
            ).get(
                "power_w"
            )
        )

        absence_minutes = (
            ausencia.get(
                "facts",
                {}
            ).get(
                "absence_minutes"
            )
        )

        resultado.append(
            _crear_senal(
                signal_type=(
                    "POTENTIAL_UNUSED_LOAD"
                ),
                area_id=area.get(
                    "id"
                ),
                area_name=area.get(
                    "name"
                ),
                entity_id=carga.get(
                    "entity_id"
                ),
                device_id=(
                    carga.get(
                        "device",
                        {}
                    ).get(
                        "id"
                    )
                ),
                device_name=(
                    carga.get(
                        "device",
                        {}
                    ).get(
                        "name"
                    )
                ),
                facts={
                    "power_w":
                        power_w,

                    "absence_minutes":
                        absence_minutes,
                },
                assessment=_assessment(
                    severity="medium",
                    confidence=0.85,
                    persistence="sustained",
                    energy_impact="medium",
                    comfort_impact="low",
                    user_relevance="high",
                ),
            )
        )

    return resultado

def _detectar_reglas_declarativas(
    estado_actual: dict,
    historial: dict,
    ahora
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        profile_id = obs.get(
            "profile_id"
        )

        detection = obs.get(
            "detection"
        )

        if (
            not profile_id
            or not isinstance(
                detection,
                dict
            )
        ):
            continue

        resultado = evaluar_regla(
            observacion=obs,
            historial=list(
                historial.get(
                    entity_id,
                    []
                )
            ),
            regla=detection,
            ahora=ahora,
        )

        if not resultado.get(
            "matched"
        ):
            continue

        facts = dict(
            resultado.get(
                "facts",
                {}
            )
        )

        facts.update({
            "capability": obs.get(
                "capability"
            ),
            "category": obs.get(
                "category"
            ),
            "profile_id": profile_id,
        })

        señales.append(
            _crear_senal(
                signal_type=resultado.get(
                    "signal_type",
                    "GENERIC_POLICY_MATCH"
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts=facts,
                assessment=resultado.get(
                    "assessment",
                    {}
                ),
            )
        )

    return señales

def _detectar_politicas_perfil(
    estado_actual: dict
):

    señales = []

    for entity_id, obs in (
        estado_actual.items()
    ):

        policy = obs.get(
            "policy"
        )

        profile_id = obs.get(
            "profile_id"
        )

        if (
            not profile_id
            or not isinstance(
                policy,
                dict
            )
        ):
            continue

        if (
            policy.get(
                "type"
            )
            != "immediate"
        ):
            continue

        signal_type = policy.get(
            "signal_type"
        )

        activation_value = (
            policy.get(
                "activation_value"
            )
        )

        current_value = obs.get(
            "value"
        )

        if (
            current_value
            != activation_value
        ):
            continue

        if not signal_type:
            continue

        señales.append(
            _crear_senal(
                signal_type=(
                    signal_type
                ),
                area_id=obs.get(
                    "area_id"
                ),
                area_name=obs.get(
                    "area_name"
                ),
                entity_id=entity_id,
                device_id=obs.get(
                    "device_id"
                ),
                device_name=obs.get(
                    "device_name"
                ),
                facts={
                    "value":
                        current_value,

                    "capability":
                        obs.get(
                            "capability"
                        ),

                    "category":
                        obs.get(
                            "category"
                        ),

                    "priority":
                        policy.get(
                            "priority",
                            "normal"
                        ),

                    "profile_id":
                        profile_id,
                },
                assessment=(
                    _assessment_from_policy(
                        policy
                    )
                ),
            )
        )

    return señales


def detectar_senales(
    estado_actual: dict,
    historial: dict,
    ahora=None
):

    if ahora is None:
        ahora = _ahora_utc()

    señales = []
    señales.extend(
        _detectar_reglas_declarativas(
            estado_actual,
            historial,
            ahora
        )
    )
    señales.extend(
        _detectar_politicas_perfil(
            estado_actual
        )
    )

    señales.extend(
        _detectar_ocupacion(
            estado_actual,
            ahora
        )
    )

    señales.extend(
        _detectar_cargas_activas(
            estado_actual
        )
    )

    señales.extend(
        _detectar_co2_elevado(
            estado_actual,
            historial,
            ahora
        )
    )

    señales.extend(
        _detectar_co2_rising(
            estado_actual,
            historial,
            ahora
        )
    )

    señales.extend(
        _detectar_temperatura_alta(
            estado_actual,
            historial,
            ahora
        )
    )

    señales.extend(
        _detectar_pm25_elevado(
            estado_actual,
            historial,
            ahora
        )
    )

    señales.extend(
        _detectar_iluminancia_baja(
            estado_actual
        )
    )

    señales.extend(
        _correlacionar_carga_sin_ocupacion(
            señales
        )
    )

    return señales