import asyncio
import json
from engine import reasoning
from engine import registry as user_registry
from engine import scene as scene_engine
from engine.state import UserRegistry
from services.household import obtener_perfil_hogar
from services.proactive import enviar_evento_proactivo

def _log_observation(chat_id, entity_id, observation, previous_value, significant):
    if not significant:
        return
    windows = observation.get("temporal", {}).get("numeric_windows", {})
    summary = {
        "capability": observation.get("capability"),
        "value": observation.get("value"),
        "previous_value": previous_value,
        "area": observation.get("area_name"),
        "state_age_minutes": observation.get("temporal", {}).get("state_age_minutes"),
        "windows": {
            label: {"delta": w["delta"], "rate_per_minute": w["rate_per_minute"]}
            for label, w in windows.items()
        },
    }
    print(f"[{chat_id}] {entity_id}: {json.dumps(summary, ensure_ascii=False)}")

def _on_observation(state, entity_id, observation, previous_value, significant):
    _log_observation(state.chat_id, entity_id, observation, previous_value, significant)
    reasoning.procesar_observacion(state, entity_id, observation, significant)

async def _scene_sweep_loop(registry: UserRegistry):
    while True:
        for chat_id in list(registry.chat_ids()):
            state = registry.get(chat_id)
            if state is None:
                continue
            try:
                areas_pendientes = scene_engine.areas_listas(state)
                if not areas_pendientes:
                    continue
                perfil = await asyncio.to_thread(obtener_perfil_hogar, chat_id)
                household_context = (
                    perfil.get("household_profile", {}) if perfil.get("status") == "SUCCESS" else {}
                )
                await scene_engine.procesar_areas_pendientes(
                    chat_id,
                    state,
                    household_context,
                    enviar_evento_proactivo,
                    areas_pendientes=areas_pendientes,
                )
            except Exception as e:
                print(f"[{chat_id}] Error en sweep de escena: {e}")

        await asyncio.sleep(scene_engine.SWEEP_INTERVAL_SECONDS)

async def main():
    registry = UserRegistry() #registry vit en memoire, cree un seul fois et passé au deux boucles
    await asyncio.gather(
        #comme les deux recoivent la meme reference vers le meme objet, ils partagent cette memoire
        #Quand l'une ajoute un fichier, l'autre le voit directement
        user_registry.main(registry, on_observation=_on_observation),
        _scene_sweep_loop(registry),
    )

if __name__ == "__main__":
    asyncio.run(main())