import json
import os
import urllib.error
import urllib.request

NOTIFICATION_URL = os.getenv("ENERGY_NOTIFICATION_URL")
EDGE_CLOUD_TOKEN = os.getenv("EDGE_CLOUD_TOKEN")


def enviar_notificacion(notification: dict, signal: dict, chat_id: str) -> dict:
    if not notification.get("notify"):
        return {"ok": True, "sent": False, "reason": "notify=false"}

    if not NOTIFICATION_URL:
        raise RuntimeError("Falta ENERGY_NOTIFICATION_URL.")
    if not chat_id:
        raise RuntimeError("Falta chat_id.")

    payload = {
        "chat_id": str(chat_id),
        "user_id": str(chat_id),
        "message": notification.get("message"),
        "level": notification.get("level"),
        "requires_user_confirmation": notification.get("requires_user_confirmation", False),
        "signal": {
            "signal_id": signal.get("signal_id"),
            "type": signal.get("type"),
            "area": signal.get("area"),
            "device": signal.get("device"),
        },
    }

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if EDGE_CLOUD_TOKEN:
        headers["X-Edge-Token"] = EDGE_CLOUD_TOKEN

    request = urllib.request.Request(
        NOTIFICATION_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status = response.status
            raw = response.read().decode("utf-8", errors="replace").strip()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Notificación devolvió HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"No se pudo enviar la notificación: {e}") from e

    if not raw:
        return {"ok": True, "sent": True, "http_status": status}

    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": True, "sent": True, "http_status": status, "response": raw}

    if isinstance(result, dict):
        return result

    return {"ok": True, "sent": True, "http_status": status, "response": result}
