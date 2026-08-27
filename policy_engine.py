from datetime import datetime, timezone, timedelta


OPERATORS = {
    ">",
    ">=",
    "<",
    "<=",
    "==",
    "!=",
}


def _parse_timestamp(value):

    if isinstance(value, datetime):
        dt = value

    elif isinstance(value, str):
        try:

            if value.endswith("Z"):
                value = value[:-1] + "+00:00"

            dt = datetime.fromisoformat(
                value
            )

        except ValueError:
            return None

    else:
        return None

    if dt.tzinfo is None:
        dt = dt.replace(
            tzinfo=timezone.utc
        )

    return dt.astimezone(
        timezone.utc
    )


def _numero(value):

    if isinstance(value, bool):
        return None

    try:
        return float(value)

    except (
        TypeError,
        ValueError
    ):
        return None


def _comparar(
    value,
    operator,
    threshold
):

    if operator not in OPERATORS:
        return False

    if operator == ">":
        return value > threshold

    if operator == ">=":
        return value >= threshold

    if operator == "<":
        return value < threshold

    if operator == "<=":
        return value <= threshold

    if operator == "==":
        return value == threshold

    return value != threshold


def _muestras_recientes(
    historial,
    capability,
    window_seconds,
    ahora
):

    limite = (
        ahora
        - timedelta(
            seconds=window_seconds
        )
    )

    resultado = []

    for muestra in historial:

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

        if (
            not timestamp
            or timestamp < limite
        ):
            continue

        resultado.append(
            (
                timestamp,
                muestra.get(
                    "value"
                )
            )
        )

    resultado.sort(
        key=lambda item: item[0]
    )

    return resultado


def _cumple_persistencia(
    muestras,
    condition,
    min_samples,
    min_span_seconds
):

    if len(
        muestras
    ) < min_samples:
        return False

    ultimas = muestras[
        -min_samples:
    ]

    if not all(
        condition(value)
        for _, value
        in ultimas
    ):
        return False

    span = (
        ultimas[-1][0]
        - ultimas[0][0]
    ).total_seconds()

    return (
        span
        >= min_span_seconds
    )


def _evaluar_threshold(
    observacion,
    historial,
    regla,
    ahora
):

    value = _numero(
        observacion.get(
            "value"
        )
    )

    threshold = _numero(
        regla.get(
            "value"
        )
    )

    operator = regla.get(
        "operator"
    )

    if (
        value is None
        or threshold is None
        or operator not in OPERATORS
    ):
        return None

    def condition(raw_value):

        number = _numero(
            raw_value
        )

        return (
            number is not None
            and _comparar(
                number,
                operator,
                threshold
            )
        )

    if not condition(
        value
    ):
        return None

    persistence = (
        regla.get(
            "persistence"
        )
        or {}
    )

    min_samples = int(
        persistence.get(
            "min_samples",
            1
        )
    )

    min_span_seconds = float(
        persistence.get(
            "min_span_seconds",
            0
        )
    )

    window_seconds = float(
        persistence.get(
            "window_seconds",
            max(
                min_span_seconds,
                1
            )
        )
    )

    if (
        min_samples > 1
        or min_span_seconds > 0
    ):

        muestras = _muestras_recientes(
            historial,
            observacion.get(
                "capability"
            ),
            window_seconds,
            ahora
        )

        if not _cumple_persistencia(
            muestras,
            condition,
            min_samples,
            min_span_seconds
        ):
            return None

    return {
        "value": value,
        "operator": operator,
        "threshold": threshold,
    }


def _evaluar_range(
    observacion,
    regla
):

    value = _numero(
        observacion.get(
            "value"
        )
    )

    minimum = _numero(
        regla.get(
            "min"
        )
    )

    maximum = _numero(
        regla.get(
            "max"
        )
    )

    if (
        value is None
        or minimum is None
        or maximum is None
    ):
        return None

    mode = regla.get(
        "mode",
        "outside"
    )

    inside = (
        minimum
        <= value
        <= maximum
    )

    matched = (
        not inside
        if mode == "outside"
        else inside
    )

    if not matched:
        return None

    return {
        "value": value,
        "min": minimum,
        "max": maximum,
        "mode": mode,
    }


def _evaluar_boolean(
    observacion,
    regla
):

    expected = regla.get(
        "value"
    )

    value = observacion.get(
        "value"
    )

    if (
        not isinstance(
            expected,
            bool
        )
        or value is not expected
    ):
        return None

    return {
        "value": value,
        "expected": expected,
    }


def _evaluar_rate_of_change(
    observacion,
    historial,
    regla,
    ahora
):

    capability = (
        observacion.get(
            "capability"
        )
    )

    window_seconds = float(
        regla.get(
            "window_seconds",
            300
        )
    )

    minimum_delta = _numero(
        regla.get(
            "delta"
        )
    )

    direction = regla.get(
        "direction",
        "either"
    )

    if minimum_delta is None:
        return None

    muestras = _muestras_recientes(
        historial,
        capability,
        window_seconds,
        ahora
    )

    if len(
        muestras
    ) < 2:
        return None

    start = _numero(
        muestras[0][1]
    )

    end = _numero(
        muestras[-1][1]
    )

    if (
        start is None
        or end is None
    ):
        return None

    delta = (
        end
        - start
    )

    if direction == "up":

        matched = (
            delta
            >= minimum_delta
        )

    elif direction == "down":

        matched = (
            delta
            <= -minimum_delta
        )

    else:

        matched = (
            abs(delta)
            >= minimum_delta
        )

    if not matched:
        return None

    return {
        "start": start,
        "current": end,
        "delta": delta,
        "window_seconds":
            window_seconds,
    }


def evaluar_regla(
    observacion: dict,
    historial: list,
    regla: dict,
    ahora=None
):

    if ahora is None:

        ahora = datetime.now(
            timezone.utc
        )

    rule_type = regla.get(
        "type"
    )

    if rule_type == "threshold":

        facts = _evaluar_threshold(
            observacion,
            historial,
            regla,
            ahora
        )

    elif rule_type == "range":

        facts = _evaluar_range(
            observacion,
            regla
        )

    elif rule_type == "boolean":

        facts = _evaluar_boolean(
            observacion,
            regla
        )

    elif rule_type == "rate_of_change":

        facts = _evaluar_rate_of_change(
            observacion,
            historial,
            regla,
            ahora
        )

    else:

        return {
            "matched": False,
            "reason":
                "tipo de regla no soportado",
        }

    if facts is None:

        return {
            "matched": False,
        }

    return {
        "matched": True,

        "signal_type": regla.get(
            "signal_type",
            "GENERIC_POLICY_MATCH"
        ),

        "facts": facts,

        "assessment": regla.get(
            "assessment",
            {}
        ),
    }