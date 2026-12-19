"""
Multi-tenant user membership.
This is the ONLY periodic Firestore access this engine performs, and
it reads just enough to know which users exist and how to reach their
Home Assistant - never per-tick state. Everything else is pushed by
Home Assistant itself over each user's websocket (engine/ingest.py).
"""

import asyncio
from app_config import db
from engine.ingest import observar_home_assistant_usuario
from engine.state import UserRegistry

USER_REFRESH_SECONDS = 300

def _listar_usuarios_con_ha_sync() -> dict:
    usuarios = {}
    for doc in db.collection("usuarios").stream():
        data = doc.to_dict() or {}
        ha_url = data.get("ha_url")
        ha_token = data.get("ha_token")
        if ha_url and ha_token:
            usuarios[doc.id] = (ha_url.rstrip("/"), ha_token)
    return usuarios

async def listar_usuarios_con_ha() -> dict:
    return await asyncio.to_thread(_listar_usuarios_con_ha_sync)

async def main(registry: UserRegistry, on_observation=None):
    tareas: dict[str, asyncio.Task] = {}
    while True:
        try:
            usuarios = await listar_usuarios_con_ha()
        except Exception as e:
            print(f"Error listando usuarios registrados: {e}")
            usuarios = {}
        for chat_id, (ha_url, ha_token) in usuarios.items():
            if chat_id in tareas and not tareas[chat_id].done():
                continue
            state = registry.get_or_create(chat_id)
            tareas[chat_id] = asyncio.create_task(
                observar_home_assistant_usuario(chat_id, ha_url, ha_token, state, on_observation=on_observation)
            )
            print(f"Motor iniciado para usuario {chat_id}")

        for chat_id in list(tareas):
            if chat_id in usuarios:
                continue
            tareas[chat_id].cancel()
            del tareas[chat_id]
            registry.remove(chat_id)
            print(f"Motor detenido para usuario {chat_id} (ya no está registrado)")

        await asyncio.sleep(USER_REFRESH_SECONDS)
