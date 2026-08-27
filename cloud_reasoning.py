import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone


ENERGY_SIGNAL_URL = os.getenv(
    "ENERGY_SIGNAL_URL"
)

EDGE_CLOUD_TOKEN = os.getenv(
    "EDGE_CLOUD_TOKEN"
)


def _ahora_iso():

    return datetime.now(
        timezone.utc
    ).isoformat()


def preparar_contexto_area(
    signal: dict,
    estado_actual: dict
) -> list:

    area = (
        signal.get(
            "area"
        )
        or {}
    )

    area_id = area.get(
        "id"
    )

    area_name = area.get(
        "name"
    )

    if (
        not area_id
        and not area_name
    ):
        return []

    contexto = []

    for entity_id, observation in (
        estado_actual.items()
    ):

        same_area = False

        if area_id:
            same_area = (
                observation.get(
                    "area_id"
                )
                == area_id
            )

        elif area_name:
            same_area = (
                observation.get(
                    "area_name"
                )
                == area_name
            )

        if not same_area:
            continue

        contexto.append({
            "entity_id": entity_id,

            "capability": (
                observation.get(
                    "capability"
                )
            ),

            "value_type": (
                observation.get(
                    "value_type"
                )
            ),

            "value": (
                observation.get(
                    "value"
                )
            ),

            "unit": (
                observation.get(
                    "unit"
                )
            ),

            "device_name": (
                observation.get(
                    "device_name"
                )
            ),

            "timestamp": (
                observation.get(
                    "timestamp"
                )
            ),
        })

    return contexto[:30]


def preparar_payload_cloud(
    signal: dict,
    decision: dict,
    estado_actual: dict
) -> dict:

    assessment = (
        signal.get(
            "assessment"
        )
        or {}
    )

    return {
        "event_type":
            "ENERGY_SIGNAL",

        "created_at":
            _ahora_iso(),

        "signal": signal,

        "decision": {
            "decision": (
                decision.get(
                    "decision"
                )
            ),

            "reason": (
                decision.get(
                    "reason"
                )
            ),

            "assessment": (
                decision.get(
                    "assessment"
                )
                or assessment
            ),
        },

        "area_context":
            preparar_contexto_area(
                signal,
                estado_actual
            ),
    }


def solicitar_razonamiento_cloud(
    signal: dict,
    decision: dict,
    estado_actual: dict,
    timeout=90
) -> dict:

    if not ENERGY_SIGNAL_URL:

        raise RuntimeError(
            "Falta ENERGY_SIGNAL_URL."
        )

    payload = (
        preparar_payload_cloud(
            signal,
            decision,
            estado_actual
        )
    )

    body = json.dumps(
        payload,
        ensure_ascii=False
    ).encode(
        "utf-8"
    )

    headers = {
        "Content-Type":
            "application/json",

        "Accept":
            "application/json",
    }

    if EDGE_CLOUD_TOKEN:

        headers[
            "X-Edge-Token"
        ] = EDGE_CLOUD_TOKEN

    request = urllib.request.Request(
        ENERGY_SIGNAL_URL,
        data=body,
        headers=headers,
        method="POST"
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
            "Cloud reasoning devolvió "
            f"HTTP {e.code}: {detail}"
        ) from e

    except urllib.error.URLError as e:

        raise RuntimeError(
            "No se pudo contactar "
            "con cloud reasoning: "
            f"{e}"
        ) from e

    try:

        result = json.loads(
            raw
        )

    except json.JSONDecodeError as e:

        raise RuntimeError(
            "Cloud reasoning no devolvió "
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