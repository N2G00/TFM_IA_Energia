import copy
import hashlib
import json
import os
import re
import shutil
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

from device_profiles import guardar_perfil, validar_perfil


ONBOARDING_CLASSIFIER_URL = os.getenv(
    "ONBOARDING_CLASSIFIER_URL"
)

MIN_AUTO_INSTALL_CONFIDENCE = 0.80
MIN_IMMEDIATE_CONFIDENCE = 0.95

ONBOARDING_FILE = Path(
    os.getenv(
        "DEVICE_ONBOARDING_FILE",
        Path(__file__).with_name(
            "device_onboarding.json"
        ),
    )
)

BACKUP_FILE = Path(
    str(ONBOARDING_FILE) + ".backup"
)


STATUS_UNKNOWN_PENDING = "UNKNOWN_PENDING"
STATUS_SENT_TO_CLOUD = "SENT_TO_CLOUD"
STATUS_RETRY_PENDING = "RETRY_PENDING"
STATUS_PROFILE_INSTALLED = "PROFILE_INSTALLED"
STATUS_REQUIRES_REVIEW = "REQUIRES_REVIEW"
STATUS_REJECTED = "REJECTED"
STATUS_UNSUPPORTED = "UNSUPPORTED"


IGNORED_DOMAINS = {
    "button",
    "update",
}

IGNORED_ENTITY_CATEGORIES = {
    "config",
    "diagnostic",
}

ONBOARDING_DOMAINS = {
    "sensor",
    "binary_sensor",
    "switch",
    "light",
    "climate",
    "fan",
    "cover",
    "lock",
}


RETRY_DELAYS_SECONDS = (
    60,
    300,
    900,
    3600,
)

MAX_RETRY_ATTEMPTS = 5
SENT_TIMEOUT_SECONDS = 120

_REGISTRY_LOCK = threading.RLock()


def _ahora():
    return datetime.now(
        timezone.utc
    )


def _ahora_iso():
    return _ahora().isoformat()


def _texto_seguro(
    value,
    max_length=200
):
    if value is None:
        return None

    value = str(
        value
    ).strip()

    return value[
        :max_length
    ]


def _nuevo_registro():
    return {
        "version": 1,
        "entities": {},
    }


def _leer_json(
    path: Path
):
    with path.open(
        "r",
        encoding="utf-8"
    ) as f:

        return json.load(
            f
        )


def cargar_registro_onboarding():
    with _REGISTRY_LOCK:

        if not ONBOARDING_FILE.exists():
            return _nuevo_registro()

        try:

            data = _leer_json(
                ONBOARDING_FILE
            )

        except Exception as e:

            print(
                "No se pudo leer "
                f"device_onboarding.json: {e}"
            )

            if BACKUP_FILE.exists():

                try:

                    data = _leer_json(
                        BACKUP_FILE
                    )

                    print(
                        "Se cargó la copia "
                        "de seguridad de onboarding."
                    )

                except Exception:

                    return (
                        _nuevo_registro()
                    )

            else:

                return (
                    _nuevo_registro()
                )

        if not isinstance(
            data,
            dict
        ):
            return _nuevo_registro()

        if not isinstance(
            data.get(
                "entities"
            ),
            dict
        ):
            data[
                "entities"
            ] = {}

        data.setdefault(
            "version",
            1
        )

        return data


def _guardar_registro_atomico(
    data: dict
):
    with _REGISTRY_LOCK:

        ONBOARDING_FILE.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        tmp_file = Path(
            str(ONBOARDING_FILE)
            + ".tmp"
        )

        if ONBOARDING_FILE.exists():

            shutil.copy2(
                ONBOARDING_FILE,
                BACKUP_FILE
            )

        with tmp_file.open(
            "w",
            encoding="utf-8"
        ) as f:

            json.dump(
                data,
                f,
                ensure_ascii=False,
                indent=2
            )

            f.flush()

            os.fsync(
                f.fileno()
            )

        comprobacion = _leer_json(
            tmp_file
        )

        if not isinstance(
            comprobacion,
            dict
        ):
            raise RuntimeError(
                "El registro temporal "
                "de onboarding no es válido."
            )

        os.replace(
            tmp_file,
            ONBOARDING_FILE
        )


def entidad_elegible_para_onboarding(
    entity: dict,
    contexto: dict
) -> bool:

    entity_id = entity.get(
        "entity_id"
    )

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

    area_id = contexto.get(
        "area_id"
    )

    device_id = contexto.get(
        "device_id"
    )

    entity_category = contexto.get(
        "entity_category"
    )

    if not entity_id:
        return False

    if state in {
        None,
        "unknown",
        "unavailable",
    }:
        return False

    if (
        entity_category
        in IGNORED_ENTITY_CATEGORIES
    ):
        return False

    if (
        domain
        in IGNORED_DOMAINS
    ):
        return False

    if (
        domain
        not in ONBOARDING_DOMAINS
    ):
        return False

    if device_class == "timestamp":
        return False

    if not any([
        area_id,
        device_class,
        unit,
    ]):
        return False

    if (
        not device_id
        and not area_id
        and not device_class
        and not unit
    ):
        return False

    if (
        device_class
        in {
            "enum",
            "timestamp",
        }
        and not area_id
        and not unit
    ):
        return False

    return True


def preparar_metadata_desconocida(
    entity: dict,
    contexto: dict
) -> dict:

    return {
        "entity": {

            "entity_id": (
                _texto_seguro(
                    entity.get(
                        "entity_id"
                    )
                )
            ),

            "name": (
                _texto_seguro(
                    entity.get(
                        "nombre"
                    )
                )
            ),

            "domain": (
                _texto_seguro(
                    entity.get(
                        "domain"
                    )
                )
            ),

            "device_class": (
                _texto_seguro(
                    entity.get(
                        "device_class"
                    )
                )
            ),

            "state_class": (
                _texto_seguro(
                    entity.get(
                        "state_class"
                    )
                )
            ),

            "unit": (
                _texto_seguro(
                    entity.get(
                        "unit"
                    )
                )
            ),

            "example_state": (
                _texto_seguro(
                    entity.get(
                        "state"
                    ),
                    100
                )
            ),
        },

        "device": {

            "device_id": (
                _texto_seguro(
                    contexto.get(
                        "device_id"
                    )
                )
            ),

            "name": (
                _texto_seguro(
                    contexto.get(
                        "device_name"
                    )
                )
            ),

            "manufacturer": (
                _texto_seguro(
                    contexto.get(
                        "manufacturer"
                    )
                )
            ),

            "model": (
                _texto_seguro(
                    contexto.get(
                        "model"
                    )
                )
            ),
        },

        "area": {

            "id": (
                _texto_seguro(
                    contexto.get(
                        "area_id"
                    )
                )
            ),

            "name": (
                _texto_seguro(
                    contexto.get(
                        "area_name"
                    )
                )
            ),
        },
    }


def generar_fingerprint(
    metadata: dict
) -> str:

    entity = metadata.get(
        "entity",
        {}
    )

    device = metadata.get(
        "device",
        {}
    )

    stable = {

        "entity_id": (
            entity.get(
                "entity_id"
            )
        ),

        "domain": (
            entity.get(
                "domain"
            )
        ),

        "device_class": (
            entity.get(
                "device_class"
            )
        ),

        "state_class": (
            entity.get(
                "state_class"
            )
        ),

        "unit": (
            entity.get(
                "unit"
            )
        ),

        "manufacturer": (
            device.get(
                "manufacturer"
            )
        ),

        "model": (
            device.get(
                "model"
            )
        ),
    }

    encoded = json.dumps(
        stable,
        ensure_ascii=False,
        sort_keys=True
    ).encode(
        "utf-8"
    )

    return hashlib.sha256(
        encoded
    ).hexdigest()


def registrar_entidad_desconocida(
    entity: dict,
    contexto: dict
):

    if not entidad_elegible_para_onboarding(
        entity,
        contexto
    ):
        return None

    metadata = (
        preparar_metadata_desconocida(
            entity,
            contexto
        )
    )

    fingerprint = (
        generar_fingerprint(
            metadata
        )
    )

    with _REGISTRY_LOCK:

        registro = (
            cargar_registro_onboarding()
        )

        entities = registro[
            "entities"
        ]

        existente = entities.get(
            fingerprint
        )

        if existente:

            existente[
                "last_seen"
            ] = _ahora_iso()

            existente[
                "metadata"
            ][
                "entity"
            ][
                "example_state"
            ] = (
                metadata[
                    "entity"
                ][
                    "example_state"
                ]
            )

            _guardar_registro_atomico(
                registro
            )

            return None

        now = _ahora_iso()

        candidato = {

            "fingerprint": (
                fingerprint
            ),

            "status": (
                STATUS_UNKNOWN_PENDING
            ),

            "first_seen": now,

            "last_seen": now,

            "last_attempt_at": None,

            "next_retry_at": None,

            "attempts": 0,

            "profile_id": None,

            "last_error": None,

            "metadata": metadata,
        }

        entities[
            fingerprint
        ] = candidato

        _guardar_registro_atomico(
            registro
        )

        return candidato


def _retry_due(
    item: dict
) -> bool:

    next_retry_at = item.get(
        "next_retry_at"
    )

    if not next_retry_at:
        return True

    try:

        return (
            datetime.fromisoformat(
                next_retry_at
            )
            <= _ahora()
        )

    except (
        TypeError,
        ValueError
    ):
        return True


def _sent_stale(
    item: dict
) -> bool:

    last_attempt_at = item.get(
        "last_attempt_at"
    )

    if not last_attempt_at:
        return True

    try:

        last_attempt = (
            datetime.fromisoformat(
                last_attempt_at
            )
        )

    except (
        TypeError,
        ValueError
    ):
        return True

    return (
        (
            _ahora()
            - last_attempt
        ).total_seconds()
        >= SENT_TIMEOUT_SECONDS
    )


def obtener_pendientes():

    with _REGISTRY_LOCK:

        registro = (
            cargar_registro_onboarding()
        )

        pendientes = []

        for item in (
            registro[
                "entities"
            ].values()
        ):

            status = item.get(
                "status"
            )

            if (
                status
                == STATUS_UNKNOWN_PENDING
            ):

                pendientes.append(
                    item
                )

            elif (
                status
                == STATUS_RETRY_PENDING
                and _retry_due(
                    item
                )
            ):

                pendientes.append(
                    item
                )

            elif (
                status
                == STATUS_SENT_TO_CLOUD
                and _sent_stale(
                    item
                )
            ):

                pendientes.append(
                    item
                )

        return pendientes


def _actualizar_estado(
    fingerprint: str,
    status: str,
    profile_id=None,
    error=None,
    next_retry_at=None,
    clear_error=False,
):

    with _REGISTRY_LOCK:

        registro = (
            cargar_registro_onboarding()
        )

        item = (
            registro[
                "entities"
            ].get(
                fingerprint
            )
        )

        if not item:
            return False

        item[
            "status"
        ] = status

        item[
            "last_seen"
        ] = _ahora_iso()

        if profile_id is not None:

            item[
                "profile_id"
            ] = profile_id

        if clear_error:

            item[
                "last_error"
            ] = None

        elif error is not None:

            item[
                "last_error"
            ] = _texto_seguro(
                error,
                500
            )

        item[
            "next_retry_at"
        ] = next_retry_at

        _guardar_registro_atomico(
            registro
        )

        return True


def marcar_enviado(
    fingerprint: str
):

    with _REGISTRY_LOCK:

        registro = (
            cargar_registro_onboarding()
        )

        item = (
            registro[
                "entities"
            ].get(
                fingerprint
            )
        )

        if not item:
            return False

        item[
            "status"
        ] = STATUS_SENT_TO_CLOUD

        item[
            "attempts"
        ] = (
            int(
                item.get(
                    "attempts",
                    0
                )
            )
            + 1
        )

        item[
            "last_attempt_at"
        ] = _ahora_iso()

        item[
            "last_seen"
        ] = _ahora_iso()

        item[
            "next_retry_at"
        ] = None

        item[
            "last_error"
        ] = None

        _guardar_registro_atomico(
            registro
        )

        return True


def marcar_perfil_instalado(
    fingerprint: str,
    profile_id: str
):

    return _actualizar_estado(
        fingerprint,
        STATUS_PROFILE_INSTALLED,
        profile_id=profile_id,
        clear_error=True
    )


def marcar_rechazado(
    fingerprint: str,
    error: str
):

    return _actualizar_estado(
        fingerprint,
        STATUS_REJECTED,
        error=error
    )


def marcar_revision(
    fingerprint: str,
    error: str
):

    return _actualizar_estado(
        fingerprint,
        STATUS_REQUIRES_REVIEW,
        error=error
    )


def marcar_no_soportado(
    fingerprint: str,
    error=None
):

    return _actualizar_estado(
        fingerprint,
        STATUS_UNSUPPORTED,
        error=error
    )


def marcar_reintento(
    fingerprint: str,
    error: str
):

    with _REGISTRY_LOCK:

        registro = (
            cargar_registro_onboarding()
        )

        item = (
            registro[
                "entities"
            ].get(
                fingerprint
            )
        )

        if not item:
            return None

        attempts = int(
            item.get(
                "attempts",
                0
            )
        )

        if (
            attempts
            >= MAX_RETRY_ATTEMPTS
        ):

            status = (
                STATUS_REQUIRES_REVIEW
            )

            item[
                "status"
            ] = status

            item[
                "last_error"
            ] = _texto_seguro(
                "Máximo de reintentos "
                f"alcanzado: {error}",
                500
            )

            item[
                "next_retry_at"
            ] = None

        else:

            status = (
                STATUS_RETRY_PENDING
            )

            index = min(
                max(
                    attempts - 1,
                    0
                ),
                len(
                    RETRY_DELAYS_SECONDS
                ) - 1
            )

            delay = (
                RETRY_DELAYS_SECONDS[
                    index
                ]
            )

            item[
                "status"
            ] = status

            item[
                "last_error"
            ] = _texto_seguro(
                error,
                500
            )

            item[
                "next_retry_at"
            ] = (
                _ahora()
                + timedelta(
                    seconds=delay
                )
            ).isoformat()

        item[
            "last_seen"
        ] = _ahora_iso()

        _guardar_registro_atomico(
            registro
        )

        return status


def _generar_profile_id(
    capability: str,
    fingerprint: str
) -> str:

    capability = (
        capability
        or "learned"
    )

    capability = re.sub(
        r"[^a-z0-9_]+",
        "_",
        capability.lower()
    ).strip(
        "_"
    )

    return (
        f"learned_"
        f"{capability}_"
        f"{fingerprint[:12]}"
    )


def solicitar_clasificacion_cloud(
    candidato: dict,
    timeout=30
) -> dict:

    if not ONBOARDING_CLASSIFIER_URL:

        raise RuntimeError(
            "Falta "
            "ONBOARDING_CLASSIFIER_URL."
        )

    payload = {

        "fingerprint": (
            candidato.get(
                "fingerprint"
            )
        ),

        "metadata": (
            candidato.get(
                "metadata"
            )
        ),
    }

    body = json.dumps(
        payload,
        ensure_ascii=False
    ).encode(
        "utf-8"
    )

    request = (
        urllib.request.Request(
            ONBOARDING_CLASSIFIER_URL,
            data=body,
            headers={
                "Content-Type":
                    "application/json",

                "Accept":
                    "application/json",
            },
            method="POST"
        )
    )

    try:

        with urllib.request.urlopen(
            request,
            timeout=timeout
        ) as response:

            raw = (
                response
                .read()
                .decode(
                    "utf-8"
                )
            )

    except urllib.error.HTTPError as e:

        detail = (
            e.read()
            .decode(
                "utf-8",
                errors="replace"
            )
        )

        raise RuntimeError(
            "Clasificador cloud "
            f"devolvió HTTP {e.code}: "
            f"{detail}"
        ) from e

    except urllib.error.URLError as e:

        raise RuntimeError(
            "No se pudo contactar "
            "con el clasificador cloud: "
            f"{e}"
        ) from e

    try:

        result = json.loads(
            raw
        )

    except json.JSONDecodeError as e:

        raise RuntimeError(
            "El clasificador no devolvió "
            f"JSON válido: {e}"
        ) from e

    if not isinstance(
        result,
        dict
    ):

        raise RuntimeError(
            "Respuesta cloud inválida."
        )

    return result


def _perfil_puede_instalarse_auto(
    resultado: dict
) -> tuple[bool, str]:

    confidence = resultado.get(
        "confidence"
    )

    if not isinstance(
        confidence,
        (
            int,
            float,
        )
    ):

        return (
            False,
            "confidence inválido"
        )

    profile = resultado.get(
        "profile"
    )

    if not isinstance(
        profile,
        dict
    ):

        return (
            False,
            "profile ausente"
        )

    policy = profile.get(
        "policy",
        {}
    )

    policy_type = policy.get(
        "type"
    )

    priority = policy.get(
        "priority",
        "normal"
    )

    if (
        policy_type
        == "contextual"
    ):

        if (
            confidence
            < MIN_AUTO_INSTALL_CONFIDENCE
        ):

            return (
                False,
                "confianza insuficiente "
                "para auto-instalación"
            )

        return (
            True,
            "contextual"
        )

    if (
        policy_type
        == "immediate"
    ):

        if (
            confidence
            < MIN_IMMEDIATE_CONFIDENCE
        ):

            return (
                False,
                "confianza insuficiente "
                "para política immediate"
            )

        if (
            priority
            == "critical"
        ):

            return (
                False,
                "perfil crítico requiere "
                "validación adicional"
            )

        return (
            True,
            "immediate"
        )

    return (
        False,
        "política no soportada"
    )


def _validar_match_con_candidato(
    profile: dict,
    candidato: dict
):

    match = profile.get(
        "match",
        {}
    )

    metadata = candidato.get(
        "metadata",
        {}
    )

    entity = metadata.get(
        "entity",
        {}
    )

    device = metadata.get(
        "device",
        {}
    )

    expected = {

        "domain": (
            entity.get(
                "domain"
            )
        ),

        "device_class": (
            entity.get(
                "device_class"
            )
        ),

        "unit": (
            entity.get(
                "unit"
            )
        ),

        "manufacturer": (
            device.get(
                "manufacturer"
            )
        ),

        "model": (
            device.get(
                "model"
            )
        ),
    }

    for (
        field,
        candidate_value
    ) in expected.items():

        if (
            field not in match
            or match.get(
                field
            ) is None
        ):
            continue

        if candidate_value is None:

            raise ValueError(
                "El perfil intenta usar "
                f"{field}, pero el candidato "
                "no lo aporta."
            )

        if (
            str(
                match[
                    field
                ]
            ).strip().lower()
            !=
            str(
                candidate_value
            ).strip().lower()
        ):

            raise ValueError(
                f"El match de {field} "
                "no coincide con el "
                "dispositivo observado."
            )

    entity_id_contains = (
        match.get(
            "entity_id_contains"
        )
    )

    if entity_id_contains:

        entity_id = str(
            entity.get(
                "entity_id"
            )
            or ""
        ).lower()

        if (
            str(
                entity_id_contains
            ).lower()
            not in entity_id
        ):

            raise ValueError(
                "entity_id_contains "
                "no coincide con la entidad."
            )

    name_contains = match.get(
        "name_contains"
    )

    if name_contains:

        name = str(
            entity.get(
                "name"
            )
            or ""
        ).lower()

        if (
            str(
                name_contains
            ).lower()
            not in name
        ):

            raise ValueError(
                "name_contains "
                "no coincide con la entidad."
            )


def construir_perfil_local(
    candidato: dict,
    resultado: dict
) -> dict:

    cloud_profile = resultado.get(
        "profile"
    )

    if not isinstance(
        cloud_profile,
        dict
    ):

        raise ValueError(
            "No existe perfil cloud."
        )

    profile = copy.deepcopy(
        cloud_profile
    )

    fingerprint = candidato.get(
        "fingerprint"
    )

    if not fingerprint:

        raise ValueError(
            "fingerprint ausente."
        )

    capability = (
        profile.get(
            "semantic",
            {}
        ).get(
            "capability"
        )
    )

    profile[
        "profile_id"
    ] = _generar_profile_id(
        capability,
        fingerprint
    )

    profile[
        "confidence"
    ] = float(
        resultado.get(
            "confidence"
        )
    )

    profile[
        "validated"
    ] = True

    profile[
        "enabled"
    ] = True

    profile[
        "source"
    ] = "llm"

    _validar_match_con_candidato(
        profile,
        candidato
    )

    return profile


def procesar_candidato_onboarding(
    candidato: dict
) -> dict:

    fingerprint = candidato.get(
        "fingerprint"
    )

    if not fingerprint:

        return {
            "ok": False,
            "status": STATUS_REJECTED,
            "error": (
                "fingerprint ausente"
            ),
        }

    try:

        marcar_enviado(
            fingerprint
        )

        resultado = (
            solicitar_clasificacion_cloud(
                candidato
            )
        )

        if not resultado.get(
            "ok"
        ):

            error = (
                resultado.get(
                    "error"
                )
                or "respuesta cloud inválida"
            )

            status = (
                marcar_reintento(
                    fingerprint,
                    error
                )
                or STATUS_RETRY_PENDING
            )

            return {
                "ok": False,
                "status": status,
                "error": error,
            }

        classification = (
            resultado.get(
                "classification"
            )
        )

        if (
            classification
            == "UNSUPPORTED"
        ):

            reason = resultado.get(
                "reason"
            )

            marcar_no_soportado(
                fingerprint,
                reason
            )

            return {
                "ok": True,
                "status": (
                    STATUS_UNSUPPORTED
                ),
                "reason": reason,
            }

        if (
            classification
            == "UNCERTAIN"
        ):

            reason = (
                resultado.get(
                    "reason"
                )
                or "Clasificación incierta."
            )

            marcar_revision(
                fingerprint,
                reason
            )

            return {
                "ok": True,
                "status": (
                    STATUS_REQUIRES_REVIEW
                ),
                "reason": reason,
            }

        if (
            classification
            != "PROFILE"
        ):

            raise ValueError(
                "classification "
                "no soportada: "
                f"{classification}"
            )

        (
            puede_instalarse,
            motivo
        ) = (
            _perfil_puede_instalarse_auto(
                resultado
            )
        )

        if not puede_instalarse:

            marcar_revision(
                fingerprint,
                motivo
            )

            return {
                "ok": True,
                "status": (
                    STATUS_REQUIRES_REVIEW
                ),
                "reason": motivo,
            }

        perfil = (
            construir_perfil_local(
                candidato,
                resultado
            )
        )

        validar_perfil(
            perfil
        )

        guardar_perfil(
            perfil
        )

        marcar_perfil_instalado(
            fingerprint,
            perfil[
                "profile_id"
            ]
        )

        return {
            "ok": True,

            "status": (
                STATUS_PROFILE_INSTALLED
            ),

            "profile_id": (
                perfil[
                    "profile_id"
                ]
            ),

            "capability": (
                perfil[
                    "semantic"
                ][
                    "capability"
                ]
            ),

            "confidence": (
                perfil[
                    "confidence"
                ]
            ),
        }

    except RuntimeError as e:

        status = (
            marcar_reintento(
                fingerprint,
                str(e)
            )
            or STATUS_RETRY_PENDING
        )

        return {
            "ok": False,
            "status": status,
            "error": str(e),
        }

    except Exception as e:

        marcar_rechazado(
            fingerprint,
            str(e)
        )

        return {
            "ok": False,
            "status": STATUS_REJECTED,
            "error": str(e),
        }