import json
import os
import threading
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from app_config import db

SPAIN_TZ = ZoneInfo("Europe/Madrid")

_pvpc_price_cache = {}
_pvpc_price_cache_lock = threading.Lock()


def consultar_precio_luz(chat_id: str) -> str:
    """Obtiene el precio de la electricidad según la tarifa configurada del usuario."""
    doc_ref = db.collection("usuarios").document(str(chat_id))
    doc = doc_ref.get()
    if not doc.exists:
        return json.dumps(
            {
                "status": "MISSING_CONTRACT_TYPE",
                "message": "Pregunta si tiene PVPC o Mercado Libre.",
            }
        )
    user_data = doc.to_dict()
    config = user_data.get("electricity_config")
    if isinstance(config, dict):
        contract_type = config.get("contract_type")
    elif isinstance(config, str):
        contract_type = config
    else:
        contract_type = None
    if not contract_type:
        return json.dumps(
            {
                "status": "MISSING_CONTRACT_TYPE",
                "message": "Pregúntale si tiene PVPC o Mercado Libre.",
            }
        )
    if contract_type == "MERCADO_LIBRE":
        rate = config.get("fixed_rate_kwh") if isinstance(config, dict) else None
        if rate is None:
            return json.dumps(
                {
                    "status": "MISSING_FIXED_RATE",
                    "message": "Especifica tu precio en €/kWh.",
                }
            )
        return json.dumps(
            {
                "status": "SUCCESS",
                "tipo_contrato": "MERCADO_LIBRE",
                "precio_actual_kwh": rate,
                "unidad": "EUR/kWh",
            }
        )
    if contract_type == "PVPC":
        url = "https://api.esios.ree.es/indicators/1001"
        hoy = datetime.now().strftime("%Y-%m-%d")
        hora_ahora = datetime.now().strftime("%H")
        token = os.getenv("ESIOS_API_KEY")
        if not token:
            return json.dumps(
                {"status": "CONFIG_ERROR", "message": "Falta ESIOS_API_KEY."},
                ensure_ascii=False,
            )
        headers = {
            "Accept": "application/json; application/vnd.esios-api-v1+json",
            "Content-Type": "application/json",
            "x-api-key": token,
        }
        params = {"start_date": f"{hoy}T00:00", "end_date": f"{hoy}T23:59"}
        try:
            response = requests.get(url, params=params, headers=headers, timeout=10)
            if response.status_code == 200:
                data = response.json()
                valores = data["indicator"]["values"]
                precio_actual_kwh = None
                proximos_precios = []
                for v in valores:
                    if v["geo_id"] == 8741:
                        hora_dato = v["datetime"].split("T")[1][:2]
                        precio_kwh = round(v["value"] / 1000, 4)
                        info = {"hora": f"{hora_dato}:00", "precio_kwh": precio_kwh}
                        if hora_dato == hora_ahora:
                            precio_actual_kwh = precio_kwh
                        proximos_precios.append(info)
                return json.dumps(
                    {
                        "status": "SUCCESS",
                        "tipo_contrato": "PVPC",
                        "fecha": hoy,
                        "hora_actual": f"{hora_ahora}:00",
                        "precio_actual_kwh": precio_actual_kwh,
                        "unidad": "EUR/kWh",
                        "lista_hoy": proximos_precios,
                    },
                    indent=2,
                )
            else:
                return json.dumps(
                    {
                        "status": "ERROR",
                        "message": f"Error de API ESIOS: {response.status_code}",
                    }
                )
        except Exception as e:
            return json.dumps({"status": "ERROR", "message": f"Error ESIOS: {str(e)}"})

def actualizar_config_tarifa(
    chat_id: str, contract_type: str, fixed_rate: float = None
) -> str:
    """Guarda la tarifa del usuario en Firestore."""
    contract_raw = str(contract_type).upper().strip()
    if "PVPC" in contract_raw or "REGULADO" in contract_raw:
        final_type = "PVPC"
    elif "LIBRE" in contract_raw or "FIJO" in contract_raw:
        final_type = "MERCADO_LIBRE"
    else:
        final_type = contract_raw
    doc_ref = db.collection("usuarios").document(str(chat_id))
    config_dict = {"contract_type": final_type}
    if final_type == "MERCADO_LIBRE" and fixed_rate is not None:
        config_dict["fixed_rate_kwh"] = float(fixed_rate)
    doc_ref.set({"electricity_config": config_dict}, merge=True)
    return (
        f"ÉXITO: Tarifa {final_type} guardada correctamente para el usuario {chat_id}."
    )

def obtener_precio_para_instante(chat_id: str, instante_utc: datetime):
    try:
        user_doc = db.collection("usuarios").document(str(chat_id)).get()
        if not user_doc.exists:
            return None

        user_data = user_doc.to_dict()
        config = user_data.get("electricity_config")
        if isinstance(config, dict):
            contract_type = config.get("contract_type")
        elif isinstance(config, str):
            contract_type = config
        else:
            return None

        if contract_type == "MERCADO_LIBRE":
            if not isinstance(config, dict):
                return None
            rate = config.get("fixed_rate_kwh")
            if rate is None:
                return None
            return float(rate)

        if contract_type != "PVPC":
            return None

        local_dt = instante_utc.astimezone(SPAIN_TZ)
        date_key = local_dt.date().isoformat()
        cache_key = (str(chat_id), date_key)

        with _pvpc_price_cache_lock:
            cached = _pvpc_price_cache.get(cache_key)

        if cached is None:
            token = os.getenv("ESIOS_API_KEY")
            if not token:
                return None

            headers = {
                "Accept": "application/json; application/vnd.esios-api-v1+json",
                "Content-Type": "application/json",
                "x-api-key": token,
            }
            params = {"start_date": f"{date_key}T00:00", "end_date": f"{date_key}T23:59"}
            response = requests.get(
                "https://api.esios.ree.es/indicators/1001",
                params=params,
                headers=headers,
                timeout=10,
            )
            if response.status_code != 200:
                return None

            values = response.json().get("indicator", {}).get("values", [])
            prices = {}
            for value in values:
                if value.get("geo_id") != 8741:
                    continue
                raw_datetime = value.get("datetime")
                raw_price = value.get("value")
                if raw_datetime is None or raw_price is None:
                    continue
                try:
                    price_dt = datetime.fromisoformat(raw_datetime.replace("Z", "+00:00")).astimezone(SPAIN_TZ)
                    prices[price_dt.hour] = float(raw_price) / 1000.0
                except Exception:
                    continue

            if not prices:
                return None

            with _pvpc_price_cache_lock:
                _pvpc_price_cache[cache_key] = prices
            cached = prices

        return cached.get(local_dt.hour)

    except Exception as e:
        print("[MEASUREMENT] Error obteniendo precio:", e)
        return None

def planificar_tarea(
    chat_id: str, dispositivo: str, duracion_horas: int = 1
) -> str:
    """Busca el tramo horario más económico para una tarea específica."""
    precios_json = consultar_precio_luz(chat_id=chat_id)
    precios_dict = json.loads(precios_json)
    if "lista_hoy" not in precios_dict:
        return json.dumps(
            {
                "status": "ERROR",
                "message": "No se puede planificar por horas: el usuario tiene una tarifa fija o faltan datos.",
            },
            ensure_ascii=False,
        )
    lista_precios = precios_dict["lista_hoy"]
    mejor_hora = ""
    precio_minimo = float("inf")
    for i in range(len(lista_precios) - duracion_horas + 1):
        ventana = lista_precios[i : i + duracion_horas]
        precio_medio = sum(p["precio_kwh"] for p in ventana) / duracion_horas
        if precio_medio < precio_minimo:
            precio_minimo = precio_medio
            mejor_hora = ventana[0]["hora"]
    return json.dumps(
        {
            "dispositivo": dispositivo,
            "recomendacion": f"La mejor hora para iniciar es a las {mejor_hora}",
            "precio_medio_estimado_kwh": round(precio_minimo, 4),
            "ahorro_respecto_ahora": "Calculado por el modelo de IA",
        },
        indent=2,
        ensure_ascii=False,
    )
