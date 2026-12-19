import requests

from app_config import PROACTIVE_CONTEXT_URL


def enviar_evento_proactivo(payload: dict) -> dict:
    if not PROACTIVE_CONTEXT_URL:
        raise RuntimeError("PROACTIVE_CONTEXT_URL no está configurada")

    response = requests.post(PROACTIVE_CONTEXT_URL, json=payload, timeout=(5, 60))
    response.raise_for_status()

    n8n_response = None
    if response.text.strip():
        try:
            n8n_response = response.json()
        except ValueError:
            n8n_response = {"raw": response.text[:500]}

    return {
        "ok": True,
        "accepted": True,
        "http_status": response.status_code,
        "n8n_response": n8n_response,
    }
