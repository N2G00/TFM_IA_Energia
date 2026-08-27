import json
import os
import re
import shutil
from pathlib import Path

PROFILE_FILE = Path(os.getenv(
    "DEVICE_PROFILES_FILE",
    Path(__file__).with_name("device_profiles.json"),
))
BACKUP_FILE = Path(str(PROFILE_FILE) + ".backup")

ALLOWED_CATEGORIES = {
    "safety", "energy", "presence", "environment",
    "control", "state", "other",
}
ALLOWED_VALUE_TYPES = {"boolean", "numeric", "string", "enum"}
ALLOWED_TRANSFORMS = {
    "identity", "boolean_map", "numeric",
    "enum_map", "invert_boolean",
}
ALLOWED_POLICIES = {"immediate", "contextual"}
ALLOWED_PRIORITIES = {"low", "normal", "high", "critical"}
MATCH_FIELDS = {
    "domain", "device_class", "unit", "manufacturer", "model",
    "entity_id_contains", "name_contains",
}

ALLOWED_DETECTION_TYPES = {
    "threshold", "range", "boolean", "rate_of_change",
}
ALLOWED_OPERATORS = {">", ">=", "<", "<=", "==", "!="}
ALLOWED_RANGE_MODES = {"inside", "outside"}
ALLOWED_DIRECTIONS = {"up", "down", "either"}
ALLOWED_SEVERITIES = {"low", "medium", "high", "critical"}
ALLOWED_IMPACTS = {"none", "low", "medium", "high", "unknown"}
ALLOWED_RELEVANCE = {"low", "medium", "high"}
ALLOWED_PERSISTENCE_LABELS = {
    "current", "transient", "sustained", "trend",
    "immediate", "contextual", "unknown",
}


def _texto(value):
    return None if value is None else str(value).strip()


def _texto_lower(value):
    value = _texto(value)
    return None if value is None else value.lower()


def _validar_identificador(value, nombre, pattern):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"{nombre} no tiene un formato válido: {value}")


def _numero(value, nombre):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{nombre} debe ser numérico.")
    return float(value)


def _validar_assessment(assessment):
    if assessment is None:
        return

    if not isinstance(assessment, dict):
        raise ValueError("detection.assessment debe ser un objeto.")

    allowed = {
        "severity",
        "confidence",
        "persistence",
        "energy_impact",
        "comfort_impact",
        "user_relevance",
    }

    unknown = set(assessment) - allowed

    if unknown:
        raise ValueError(
            f"Campos assessment no permitidos: {sorted(unknown)}"
        )

    severity = assessment.get("severity")

    if (
        severity is not None
        and severity not in ALLOWED_SEVERITIES
    ):
        raise ValueError("assessment.severity no permitido.")

    confidence = assessment.get("confidence")

    if confidence is not None:
        confidence = _numero(
            confidence,
            "assessment.confidence",
        )

        if not 0 <= confidence <= 1:
            raise ValueError(
                "assessment.confidence debe estar entre 0 y 1."
            )

    persistence = assessment.get("persistence")

    if (
        persistence is not None
        and persistence not in ALLOWED_PERSISTENCE_LABELS
    ):
        raise ValueError("assessment.persistence no permitido.")

    for field in (
        "energy_impact",
        "comfort_impact",
    ):
        value = assessment.get(field)

        if (
            value is not None
            and value not in ALLOWED_IMPACTS
        ):
            raise ValueError(
                f"assessment.{field} no permitido."
            )

    relevance = assessment.get(
        "user_relevance"
    )

    if (
        relevance is not None
        and relevance not in ALLOWED_RELEVANCE
    ):
        raise ValueError(
            "assessment.user_relevance no permitido."
        )


def _validar_persistencia(persistence):
    if persistence is None:
        return

    if not isinstance(persistence, dict):
        raise ValueError(
            "detection.persistence debe ser un objeto."
        )

    allowed = {
        "min_samples",
        "min_span_seconds",
        "window_seconds",
    }

    unknown = set(persistence) - allowed

    if unknown:
        raise ValueError(
            f"Campos persistence no permitidos: {sorted(unknown)}"
        )

    min_samples = persistence.get(
        "min_samples",
        1
    )

    if (
        isinstance(min_samples, bool)
        or not isinstance(min_samples, int)
        or not 1 <= min_samples <= 100
    ):
        raise ValueError(
            "persistence.min_samples debe estar entre 1 y 100."
        )

    min_span = _numero(
        persistence.get(
            "min_span_seconds",
            0
        ),
        "persistence.min_span_seconds",
    )

    window = _numero(
        persistence.get(
            "window_seconds",
            max(min_span, 1)
        ),
        "persistence.window_seconds",
    )

    if not 0 <= min_span <= 86400:
        raise ValueError(
            "persistence.min_span_seconds fuera de rango."
        )

    if not 1 <= window <= 604800:
        raise ValueError(
            "persistence.window_seconds fuera de rango."
        )

    if window < min_span:
        raise ValueError(
            "persistence.window_seconds no puede ser menor "
            "que min_span_seconds."
        )


def _validar_detection(
    detection,
    value_type
):
    if detection is None:
        return

    if not isinstance(detection, dict):
        raise ValueError(
            "detection debe ser un objeto o null."
        )

    detection_type = detection.get(
        "type"
    )

    if detection_type not in ALLOWED_DETECTION_TYPES:
        raise ValueError(
            f"detection.type no permitido: {detection_type}"
        )

    signal_type = detection.get(
        "signal_type"
    )

    if signal_type is not None:
        _validar_identificador(
            signal_type,
            "detection.signal_type",
            r"[A-Z][A-Z0-9_]{2,79}",
        )

    _validar_assessment(
        detection.get(
            "assessment"
        )
    )

    common = {
        "type",
        "signal_type",
        "assessment",
    }

    if detection_type == "threshold":

        allowed = common | {
            "operator",
            "value",
            "persistence",
        }

        if value_type != "numeric":
            raise ValueError(
                "threshold requiere "
                "semantic.value_type=numeric."
            )

        if (
            detection.get("operator")
            not in ALLOWED_OPERATORS
        ):
            raise ValueError(
                "detection.operator no permitido."
            )

        _numero(
            detection.get("value"),
            "detection.value",
        )

        _validar_persistencia(
            detection.get(
                "persistence"
            )
        )

    elif detection_type == "range":

        allowed = common | {
            "min",
            "max",
            "mode",
        }

        if value_type != "numeric":
            raise ValueError(
                "range requiere "
                "semantic.value_type=numeric."
            )

        minimum = _numero(
            detection.get("min"),
            "detection.min",
        )

        maximum = _numero(
            detection.get("max"),
            "detection.max",
        )

        if minimum > maximum:
            raise ValueError(
                "detection.min no puede ser mayor que max."
            )

        if (
            detection.get(
                "mode",
                "outside"
            )
            not in ALLOWED_RANGE_MODES
        ):
            raise ValueError(
                "detection.mode no permitido."
            )

    elif detection_type == "boolean":

        allowed = common | {
            "value"
        }

        if value_type != "boolean":
            raise ValueError(
                "boolean requiere "
                "semantic.value_type=boolean."
            )

        if not isinstance(
            detection.get(
                "value"
            ),
            bool
        ):
            raise ValueError(
                "detection.value debe ser boolean."
            )

    else:

        allowed = common | {
            "delta",
            "window_seconds",
            "direction",
        }

        if value_type != "numeric":
            raise ValueError(
                "rate_of_change requiere "
                "semantic.value_type=numeric."
            )

        delta = _numero(
            detection.get("delta"),
            "detection.delta",
        )

        if delta <= 0:
            raise ValueError(
                "detection.delta debe ser mayor que 0."
            )

        window = _numero(
            detection.get(
                "window_seconds",
                300
            ),
            "detection.window_seconds",
        )

        if not 1 <= window <= 604800:
            raise ValueError(
                "detection.window_seconds fuera de rango."
            )

        if (
            detection.get(
                "direction",
                "either"
            )
            not in ALLOWED_DIRECTIONS
        ):
            raise ValueError(
                "detection.direction no permitido."
            )

    unknown = (
        set(detection)
        - allowed
    )

    if unknown:
        raise ValueError(
            f"Campos detection no permitidos: {sorted(unknown)}"
        )


def validar_perfil(
    perfil: dict
) -> dict:

    if not isinstance(perfil, dict):
        raise ValueError(
            "El perfil debe ser un objeto JSON."
        )

    if perfil.get(
        "profile_version"
    ) != 1:
        raise ValueError(
            "profile_version debe ser 1."
        )

    _validar_identificador(
        perfil.get("profile_id"),
        "profile_id",
        r"[a-z0-9_.-]{3,80}",
    )

    if not isinstance(
        perfil.get("enabled"),
        bool
    ):
        raise ValueError(
            "enabled debe ser boolean."
        )

    if not isinstance(
        perfil.get("validated"),
        bool
    ):
        raise ValueError(
            "validated debe ser boolean."
        )

    confidence = _numero(
        perfil.get("confidence"),
        "confidence"
    )

    if not 0 <= confidence <= 1:
        raise ValueError(
            "confidence debe estar entre 0 y 1."
        )

    match = perfil.get(
        "match"
    )

    if not isinstance(
        match,
        dict
    ):
        raise ValueError(
            "match debe ser un objeto."
        )

    unknown = (
        set(match)
        - MATCH_FIELDS
    )

    if unknown:
        raise ValueError(
            f"Campos match no permitidos: {sorted(unknown)}"
        )

    criterios = [
        key
        for key, value
        in match.items()
        if value not in (
            None,
            ""
        )
    ]

    if len(criterios) < 2:
        raise ValueError(
            "El perfil necesita al menos "
            "2 criterios de match."
        )

    semantic = perfil.get(
        "semantic"
    )

    if not isinstance(
        semantic,
        dict
    ):
        raise ValueError(
            "semantic debe ser un objeto."
        )

    _validar_identificador(
        semantic.get(
            "capability"
        ),
        "semantic.capability",
        r"[a-z][a-z0-9_]{1,63}",
    )

    category = semantic.get(
        "category"
    )

    if category not in ALLOWED_CATEGORIES:
        raise ValueError(
            f"semantic.category no permitido: {category}"
        )

    value_type = semantic.get(
        "value_type"
    )

    if value_type not in ALLOWED_VALUE_TYPES:
        raise ValueError(
            f"semantic.value_type no permitido: {value_type}"
        )

    transform = perfil.get(
        "transform"
    )

    if not isinstance(
        transform,
        dict
    ):
        raise ValueError(
            "transform debe ser un objeto."
        )

    transform_type = transform.get(
        "type"
    )

    if transform_type not in ALLOWED_TRANSFORMS:
        raise ValueError(
            f"Transformación no permitida: {transform_type}"
        )

    if transform_type == "boolean_map":

        true_values = transform.get(
            "true_values"
        )

        false_values = transform.get(
            "false_values"
        )

        if (
            not isinstance(
                true_values,
                list
            )
            or not true_values
        ):
            raise ValueError(
                "true_values debe ser una lista no vacía."
            )

        if (
            not isinstance(
                false_values,
                list
            )
            or not false_values
        ):
            raise ValueError(
                "false_values debe ser una lista no vacía."
            )

        true_norm = {
            _texto_lower(x)
            for x in true_values
        }

        false_norm = {
            _texto_lower(x)
            for x in false_values
        }

        if true_norm & false_norm:
            raise ValueError(
                "true_values y false_values no pueden solaparse."
            )

    elif transform_type == "enum_map":

        mapping = transform.get(
            "map"
        )

        if (
            not isinstance(
                mapping,
                dict
            )
            or not mapping
        ):
            raise ValueError(
                "enum_map necesita un map no vacío."
            )

    policy = perfil.get(
        "policy"
    )

    if not isinstance(
        policy,
        dict
    ):
        raise ValueError(
            "policy debe ser un objeto."
        )

    policy_type = policy.get(
        "type"
    )

    if policy_type not in ALLOWED_POLICIES:
        raise ValueError(
            f"Política no permitida: {policy_type}"
        )

    priority = policy.get(
        "priority",
        "normal"
    )

    if priority not in ALLOWED_PRIORITIES:
        raise ValueError(
            f"Prioridad no permitida: {priority}"
        )

    if policy_type == "immediate":

        _validar_identificador(
            policy.get(
                "signal_type"
            ),
            "policy.signal_type",
            r"[A-Z][A-Z0-9_]{2,79}",
        )

        if (
            "activation_value"
            not in policy
        ):
            raise ValueError(
                "La política immediate necesita "
                "activation_value."
            )

    _validar_detection(
        perfil.get(
            "detection"
        ),
        value_type
    )

    source = perfil.get(
        "source"
    )

    if source not in {
        "builtin",
        "llm",
        "catalog",
        "manual",
    }:
        raise ValueError(
            f"source no permitido: {source}"
        )

    return perfil


def cargar_perfiles() -> list:

    if not PROFILE_FILE.exists():
        return []

    try:

        with PROFILE_FILE.open(
            "r",
            encoding="utf-8"
        ) as f:

            contenido = json.load(
                f
            )

    except Exception as e:

        print(
            f"No se pudieron cargar "
            f"los perfiles: {e}"
        )

        return []

    if not isinstance(
        contenido,
        list
    ):

        print(
            "device_profiles.json "
            "no contiene una lista."
        )

        return []

    perfiles_validos = []

    for perfil in contenido:

        try:

            validar_perfil(
                perfil
            )

            perfiles_validos.append(
                perfil
            )

        except Exception as e:

            print(
                f"Perfil semántico ignorado: {e}"
            )

    return perfiles_validos


def _guardar_lista_atomica(
    perfiles: list
):

    PROFILE_FILE.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    tmp_file = Path(
        str(PROFILE_FILE)
        + ".tmp"
    )

    if PROFILE_FILE.exists():

        shutil.copy2(
            PROFILE_FILE,
            BACKUP_FILE
        )

    with tmp_file.open(
        "w",
        encoding="utf-8"
    ) as f:

        json.dump(
            perfiles,
            f,
            ensure_ascii=False,
            indent=2
        )

        f.flush()
        os.fsync(
            f.fileno()
        )

    with tmp_file.open(
        "r",
        encoding="utf-8"
    ) as f:

        comprobacion = json.load(
            f
        )

    if not isinstance(
        comprobacion,
        list
    ):
        raise RuntimeError(
            "El archivo temporal no es válido."
        )

    os.replace(
        tmp_file,
        PROFILE_FILE
    )


def guardar_perfil(
    perfil: dict
):

    validar_perfil(
        perfil
    )

    actuales = cargar_perfiles()

    nuevos = []
    reemplazado = False

    for existente in actuales:

        if (
            existente.get(
                "profile_id"
            )
            == perfil.get(
                "profile_id"
            )
        ):

            nuevos.append(
                perfil
            )

            reemplazado = True

        else:

            nuevos.append(
                existente
            )

    if not reemplazado:

        nuevos.append(
            perfil
        )

    for item in nuevos:

        validar_perfil(
            item
        )

    _guardar_lista_atomica(
        nuevos
    )


def _perfil_coincide(
    perfil: dict,
    entity: dict
) -> bool:

    match = perfil.get(
        "match",
        {}
    )

    equality_fields = {
        "domain":
            entity.get(
                "domain"
            ),

        "device_class":
            entity.get(
                "device_class"
            ),

        "unit":
            entity.get(
                "unit"
            ),

        "manufacturer":
            entity.get(
                "manufacturer"
            ),

        "model":
            entity.get(
                "model"
            ),
    }

    for field, actual in (
        equality_fields.items()
    ):

        expected = match.get(
            field
        )

        if (
            expected is not None
            and _texto_lower(
                actual
            )
            != _texto_lower(
                expected
            )
        ):
            return False

    entity_id = _texto_lower(
        entity.get(
            "entity_id"
        )
    )

    needle = match.get(
        "entity_id_contains"
    )

    if needle is not None:

        needle = _texto_lower(
            needle
        )

        if (
            not entity_id
            or needle not in entity_id
        ):
            return False

    name = _texto_lower(
        entity.get(
            "nombre"
        )
    )

    needle = match.get(
        "name_contains"
    )

    if needle is not None:

        needle = _texto_lower(
            needle
        )

        if (
            not name
            or needle not in name
        ):
            return False

    return True


def _puntuacion_match(
    perfil: dict
) -> int:

    return sum(
        1
        for value
        in perfil.get(
            "match",
            {}
        ).values()
        if value not in (
            None,
            ""
        )
    )


def resolver_perfil_entidad(
    entity: dict
):

    candidatos = []

    for perfil in cargar_perfiles():

        if not perfil.get(
            "enabled"
        ):
            continue

        if not perfil.get(
            "validated"
        ):
            continue

        if _perfil_coincide(
            perfil,
            entity
        ):
            candidatos.append(
                perfil
            )

    if not candidatos:
        return None

    candidatos.sort(
        key=_puntuacion_match,
        reverse=True
    )

    return candidatos[0]


def aplicar_transformacion(
    perfil: dict,
    raw_value
):

    transform = perfil.get(
        "transform",
        {}
    )

    transform_type = transform.get(
        "type"
    )

    if transform_type == "identity":
        return raw_value

    if transform_type == "numeric":

        try:
            return float(
                raw_value
            )

        except (
            TypeError,
            ValueError
        ):
            return raw_value

    if transform_type == "boolean_map":

        value = _texto_lower(
            raw_value
        )

        true_values = {
            _texto_lower(x)
            for x in transform.get(
                "true_values",
                []
            )
        }

        false_values = {
            _texto_lower(x)
            for x in transform.get(
                "false_values",
                []
            )
        }

        if value in true_values:
            return True

        if value in false_values:
            return False

        return raw_value

    if transform_type == "invert_boolean":

        if isinstance(
            raw_value,
            bool
        ):
            return not raw_value

        value = _texto_lower(
            raw_value
        )

        if value in {
            "on",
            "true",
            "1",
        }:
            return False

        if value in {
            "off",
            "false",
            "0",
        }:
            return True

        return raw_value

    if transform_type == "enum_map":

        mapping = transform.get(
            "map",
            {}
        )

        value = _texto(
            raw_value
        )

        if value in mapping:
            return mapping[
                value
            ]

        value_lower = _texto_lower(
            raw_value
        )

        for key, mapped_value in (
            mapping.items()
        ):

            if (
                _texto_lower(
                    key
                )
                == value_lower
            ):
                return mapped_value

        return raw_value

    return raw_value