from fastmcp import FastMCP
from google.cloud import firestore
import json
import os
import requests
from datetime import datetime, timedelta, timezone
from starlette.requests import Request
from starlette.responses import JSONResponse
import re
import uuid
from dotenv import load_dotenv
from semantic import _normalizar_entidad_contexto
import threading
import time
from zoneinfo import ZoneInfo
load_dotenv()

mcp = FastMCP("GestorEnergeticoV2")
db = firestore.Client.from_service_account_json("credenciales_google.json")
CALENDAR_CONTEXT_URL = os.getenv( "CALENDAR_CONTEXT_URL" )
SCHEDULE_ACTION_URL = os.getenv( "SCHEDULE_ACTION_URL" )
MEASUREMENT_COMPLETED_URL = os.getenv(
    "MEASUREMENT_COMPLETED_URL"
)
@mcp.tool( description=( "Registra o actualiza la conexión de Home Assistant de un usuario. Guarda exclusivamente ha_url y ha_token. No debe utilizarse para registrar dispositivos.") )
def registrar_conexion_ha( chat_id: str, ha_url: str, ha_token: str, tipo_tarifa: str = "PVPC" ) -> str:
    if not chat_id:
        return json.dumps({ "status": "MISSING_CHAT_ID" })
    if not ha_url or not ha_token:
        return json.dumps({
            "status": "MISSING_HA_CREDENTIALS",
            "message": "Se requieren URL y token de Home Assistant."
        }, ensure_ascii=False)
    try:
        user_ref = ( db.collection("usuarios").document(str(chat_id)) )
        nuevo_usuario = not user_ref.get().exists
        data = {
            "ha_url": ha_url.rstrip("/"),
            "ha_token": ha_token,
            "electricity_config": { "contract_type": tipo_tarifa.upper() },
            "ultima_actualizacion": datetime.now().isoformat()
        }
        if nuevo_usuario:
            data["fecha_registro"] = datetime.now().isoformat()
        user_ref.set(data, merge=True)
        return json.dumps({
            "status": "SUCCESS",
            "message": "Conexión con Home Assistant guardada correctamente."
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
def _obtener_dispositivos_ha(chat_id: str) -> dict:
    """

    Función interna.

    Consulta Firestore + Home Assistant y devuelve un resultado estructurado.

    """
    if not chat_id:
        return {
            "status": "MISSING_CHAT_ID",
            "message": "No se recibió chat_id.",
            "inline_keyboard": []
        }
# 1. Buscar usuario en Firestore
    user_doc = (
        db.collection("usuarios")
        .document(str(chat_id))
        .get()
    )
    if not user_doc.exists:
        return {
            "status": "USER_NOT_FOUND",
            "message": "El usuario no está registrado.",
            "inline_keyboard": []
        }
    user_data = user_doc.to_dict()
    ha_url = user_data.get("ha_url")
    ha_token = user_data.get("ha_token")
# 2. Comprobar credenciales
    if not ha_url or not ha_token:
        return {
            "status": "HA_CREDENTIALS_MISSING",
            "message": "El usuario no tiene configurada la URL o el token de Home Assistant.",
            "inline_keyboard": []
        }
    ha_url = ha_url.rstrip("/")
    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json"
    }
# 3. Conectar con Home Assistant
    try:
        res = requests.get(
            f"{ha_url}/api/states",
            headers=headers,
            timeout=5
        )
    except requests.exceptions.Timeout:
        return {
            "status": "HA_TIMEOUT",
            "message": "Home Assistant no respondió dentro del tiempo esperado.",
            "inline_keyboard": []
        }
    except requests.exceptions.ConnectionError:
        return {
            "status": "HA_UNREACHABLE",
            "message": "No se pudo establecer conexión con Home Assistant.",
            "inline_keyboard": []
        }
    except requests.exceptions.RequestException as e:
        return {
            "status": "HA_REQUEST_ERROR",
            "message": f"Error realizando la petición a Home Assistant: {str(e)}",
            "inline_keyboard": []
        }
# 4. Diferenciar error de autenticación
    if res.status_code in (401, 403):
        return {
            "status": "HA_AUTH_ERROR",
            "message": "Home Assistant rechazó el token de acceso.",
            "http_status": res.status_code,
            "inline_keyboard": []
        }
    if res.status_code != 200:
        return {
            "status": "HA_HTTP_ERROR",
            "message": f"Home Assistant respondió con HTTP {res.status_code}.",
            "http_status": res.status_code,
            "inline_keyboard": []
        }
    try:
        states = res.json()
    except Exception:
        return {
            "status": "INVALID_HA_RESPONSE",
            "message": "Home Assistant respondió, pero la respuesta no era JSON válido.",
            "inline_keyboard": []
        }
# 5. Entidades interesantes para el sistema
    dominios_validos = (
        "switch.",
        "light.",
        "climate.",
        "cover.",
        "fan.",
        "lock.",
        "media_player.",
# IMPORTANTES PARA EL TFM:
        "sensor.",
        "binary_sensor.",
    )
    palabras_ignorar = [
        "_led",
        "_apagado_automatico",
        "_actualizacion_automatica",
        "apagar en",
        "protección de energía",
        "sobrecargado",
    ]
    keyboard = []
    entidades_encontradas = []
    for item in states:
        entity_id = item.get("entity_id", "")
        attrs = item.get("attributes", {})
        if not entity_id.startswith(dominios_validos):
            continue
# Ignorar entidades puramente internas/configuración
        if attrs.get("entity_category") in ["diagnostic", "config"]:
            continue
        if any(
            palabra in entity_id.lower()
            for palabra in palabras_ignorar
        ):
            continue
        nombre = attrs.get("friendly_name", entity_id)
        entidades_encontradas.append({
            "entity_id": entity_id,
            "nombre": nombre,
            "domain": entity_id.split(".")[0],
            "device_class": attrs.get("device_class"),
            "state": item.get("state"),
            "unit": attrs.get("unit_of_measurement")
        })
        callback_data = f"reg:{entity_id}"
# Telegram permite máximo 64 BYTES.
# NO truncamos el entity_id porque produciría un ID inválido.
        if len(callback_data.encode("utf-8")) <= 64:
            keyboard.append([
                {
                    "text": nombre,
                    "callback_data": callback_data
                }
            ])
# 6. Diferenciar "HA funciona pero no encontramos entidades"
    if not entidades_encontradas:
        return {
            "status": "NO_ELIGIBLE_DEVICES",
            "message": "Home Assistant respondió correctamente, pero no se encontraron entidades compatibles.",
            "total_entities_ha": len(states),
            "device_count": 0,
            "inline_keyboard": []
        }
    return {
        "status": "SUCCESS",
        "message": "Dispositivos obtenidos correctamente desde Home Assistant.",
        "total_entities_ha": len(states),
        "device_count": len(entidades_encontradas),
        "entities": entidades_encontradas,
        "inline_keyboard": keyboard
    }
@mcp.tool( description=( "Descubre los dispositivos y sensores disponibles en el Home Assistant del usuario. Devuelve también el estado de la conexión y errores explícitos."))
def obtener_botones_dispositivos(chat_id: str) -> str:
    try:
        resultado = _obtener_dispositivos_ha(str(chat_id))
        return json.dumps(
            resultado,
            ensure_ascii=False,
            indent=2
        )
    except Exception as e:
        return json.dumps(
            {
                "status": "INTERNAL_ERROR",
                "message": str(e),
                "inline_keyboard": []
            },
            ensure_ascii=False
        )
@mcp.custom_route("/api/botones-dispositivos",methods=["POST", "GET"])
async def api_botones_dispositivos(request: Request):
    chat_id = None
    if request.method == "POST":
        try:
            body = await request.json()
            chat_id = body.get("chat_id")
        except Exception:
            chat_id = None
    elif request.method == "GET":
        chat_id = request.query_params.get("chat_id")
    if not chat_id:
        return JSONResponse(
            {"inline_keyboard": []},
            status_code=400
        )
    resultado = _obtener_dispositivos_ha(str(chat_id))
# IMPORTANTE:
# mantenemos este endpoint compatible con tu antiguo flujo n8n.
# HTTP Request1 espera un teclado Telegram.
    return JSONResponse({
        "inline_keyboard": resultado.get("inline_keyboard", [])
    })
@mcp.custom_route("/api/delete-user", methods=["POST"])
async def delete_user(request: Request):
    try:
        data = await request.json()
        chat_id = str(data.get("chat_id", "")).strip()
# Clean any accidental equal signs or quotes passed from expressions
        if chat_id.startswith("="):
            chat_id = chat_id[1:]
        print(f"--> TARGETING FIRESTORE DOCUMENT ID: '{chat_id}'")
        if not chat_id:
            return JSONResponse(
                {"success": False, "error": "Missing chat_id"}, status_code=400
            )
        user_ref = db.collection("usuarios").document(chat_id)
# 1. Get and delete all documents in subcollection 'dispositivos'
        disp_docs = list(user_ref.collection("dispositivos").stream())
        for doc in disp_docs:
            doc.reference.delete()
            print(f"Deleted subcollection doc: {doc.id}")
# 2. Delete the main user document
        user_ref.delete()
        print(f"Successfully purged Firestore document: {chat_id}")
        return JSONResponse({"status": "success", "deleted_chat_id": chat_id})
    except Exception as e:
        print(f"Error purging account: {e}")
        return JSONResponse(
            {"status": "error", "message": str(e)}, status_code=500
        )
def detectar_anomalias(chat_id: str) -> str:
    """Revisa si algún dispositivo del usuario supera su límite normal de consumo."""
    dispositivos_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos")
    docs = dispositivos_ref.stream()
    datos_hogar = {doc.id: doc.to_dict() for doc in docs}
    anomalias = []
    for dispositivo, datos in datos_hogar.items():
        if datos.get("estado") in ["on", "encendido"]:
            limite = datos.get("limite_normal_w", 2000)
            consumo = datos.get("consumo_w", 0)
            if consumo > limite:
                anomalias.append({
                    "dispositivo": datos.get("nombre", dispositivo),
                    "alerta": f"Consumo excesivo: {consumo}W (Límite: {limite}W)"
                })
    if not anomalias:
        return "No se detectaron anomalías en los dispositivos del usuario."
    return json.dumps(anomalias, indent=2, ensure_ascii=False)
@mcp.tool(name="consultar_precio_luz")
def consultar_precio_luz(chat_id: str) -> str:
    """Obtiene el precio de la electricidad según la tarifa configurada del usuario."""
    doc_ref = db.collection("usuarios").document(str(chat_id))
    doc = doc_ref.get()
    if not doc.exists:
        return json.dumps({"status": "MISSING_CONTRACT_TYPE", "message": "Pregunta si tiene PVPC o Mercado Libre."})
    user_data = doc.to_dict()
    config = user_data.get("electricity_config")
    if isinstance(config, dict):
        contract_type = config.get("contract_type")
    elif isinstance(config, str):
        contract_type = config
    else:
        contract_type = None
    if not contract_type:
        return json.dumps({"status": "MISSING_CONTRACT_TYPE", "message": "Pregúntale si tiene PVPC o Mercado Libre."})
    if contract_type == "MERCADO_LIBRE":
        rate = config.get("fixed_rate_kwh") if isinstance(config, dict) else None
        if rate is None:
            return json.dumps({"status": "MISSING_FIXED_RATE", "message": "Especifica tu precio en €/kWh."})
        return json.dumps({"status": "SUCCESS", "tipo_contrato": "MERCADO_LIBRE", "precio_actual_kwh": rate, "unidad": "EUR/kWh"})
    if contract_type == "PVPC":
        url = "https://api.esios.ree.es/indicators/1001"
        hoy = datetime.now().strftime("%Y-%m-%d")
        hora_ahora = datetime.now().strftime("%H")
        token = os.getenv(
            "ESIOS_API_KEY"
        )
        if not token:
            return json.dumps({
                "status": "CONFIG_ERROR",
                "message": "Falta ESIOS_API_KEY."
            }, ensure_ascii=False)
        headers = {
            "Accept": "application/json; application/vnd.esios-api-v1+json",
            "Content-Type": "application/json",
            "x-api-key": token
        }
        params = {"start_date": f"{hoy}T00:00", "end_date": f"{hoy}T23:59"}
        try:
            response = requests.get(url, params=params, headers=headers, timeout=10)
            if response.status_code == 200:
                data = response.json()
                valores = data['indicator']['values']
                precio_actual_kwh = None
                proximos_precios = []
                for v in valores:
                    if v['geo_id'] == 8741:
                        hora_dato = v['datetime'].split("T")[1][:2]
                        precio_kwh = round(v['value'] / 1000, 4)
                        info = {"hora": f"{hora_dato}:00", "precio_kwh": precio_kwh}
                        if hora_dato == hora_ahora:
                            precio_actual_kwh = precio_kwh
                        proximos_precios.append(info)
                return json.dumps({
                    "status": "SUCCESS",
                    "tipo_contrato": "PVPC",
                    "fecha": hoy,
                    "hora_actual": f"{hora_ahora}:00",
                    "precio_actual_kwh": precio_actual_kwh,
                    "unidad": "EUR/kWh",
                    "lista_hoy": proximos_precios
                }, indent=2)
            else:
                return json.dumps({"status": "ERROR", "message": f"Error de API ESIOS: {response.status_code}"})
        except Exception as e:
            return json.dumps({"status": "ERROR", "message": f"Error ESIOS: {str(e)}"})
@mcp.tool(name="actualizar_config_tarifa")
def actualizar_config_tarifa(chat_id: str, contract_type: str, fixed_rate: float = None) -> str:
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
    return f"ÉXITO: Tarifa {final_type} guardada correctamente para el usuario {chat_id}."
@mcp.tool(
    name="calcular_mejor_horario_electrico",
    description=(
        "Calcula qué horario sería más económico para usar "
        "un electrodoméstico según los precios de electricidad. "
        "NO programa una ejecución futura, NO crea tareas y "
        "NO sirve para consultar sensores más adelante."
    )
)
def planificar_tarea(chat_id: str, dispositivo: str, duracion_horas: int = 1) -> str: # 1. NUEVO: Recibe chat_id
    """Busca el tramo horario más económico para una tarea específica."""
# 2. NUEVO: Le pasamos el chat_id a la función de precios
    precios_json = consultar_precio_luz(chat_id=chat_id)
    precios_dict = json.loads(precios_json)
# 3. NUEVO: Validar si ha devuelto la lista (por si es tarifa plana o hay un error de contrato)
    if "lista_hoy" not in precios_dict:
        return json.dumps({
            "status": "ERROR",
            "message": "No se puede planificar por horas: el usuario tiene una tarifa fija o faltan datos."
        }, ensure_ascii=False)
# Extraemos la lista
    lista_precios = precios_dict["lista_hoy"]
    mejor_hora = ""
    precio_minimo = float('inf')
# Calculamos la mejor ventana de tiempo
    for i in range(len(lista_precios) - duracion_horas + 1):
        ventana = lista_precios[i : i + duracion_horas]
# 4. NUEVO: Corregido de "precio" a "precio_kwh" (tal como lo escupe tu otra función)
        precio_medio = sum(p["precio_kwh"] for p in ventana) / duracion_horas
        if precio_medio < precio_minimo:
            precio_minimo = precio_medio
            mejor_hora = ventana[0]["hora"]
    return json.dumps({
        "dispositivo": dispositivo,
        "recomendacion": f"La mejor hora para iniciar es a las {mejor_hora}",
        "precio_medio_estimado_kwh": round(precio_minimo, 4), # 5. NUEVO: Corregido a kWh (y 4 decimales que suele tener)
        "ahorro_respecto_ahora": "Calculado por el modelo de IA"
    }, indent=2, ensure_ascii=False)
def _sincronizar_dispositivo_firestore(chat_id: str, entity_id: str, nombre: str, estado: str, tipo: str, consumo_w: float = 0.0):
    """Guarda/Actualiza el estado real y el consumo instantáneo en Firestore."""
    if not chat_id or not db:
        return
    try:
        doc_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos").document(entity_id)
        datos = {
            "entity_id": entity_id,
            "nombre": nombre,
            "estado": estado,
            "tipo": tipo,
            "consumo_w": consumo_w,
            "ultima_actualizacion": datetime.now().isoformat()
        }
        doc_ref.set(datos, merge=True)
    except Exception as e:
        print(f"Error al sincronizar con Firestore: {e}")
@mcp.tool( description=( "Consulta en tiempo real un dispositivo físico registrado por el usuario. Obtiene desde Home Assistant los estados actuales de todas las entidades ,asociadas al dispositivo: sensores, interruptores, clima, consumo, temperatura, humedad y cualquier otra capacidad disponible."))
def obtener_estado_dispositivo_ha(
    chat_id: str,
    dispositivo: str = ""
) -> str:
    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })
    try:
# 1. Obtener credenciales HA
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({
                "status": error
            })
        headers = {
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json"
        }
# 2. Leer todos los dispositivos físicos registrados
        devices_ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("dispositivos_v2")
        )
        device_docs = list(devices_ref.stream())
        if not device_docs:
            return json.dumps({
                "status": "NO_REGISTERED_DEVICES",
                "message": "El usuario no tiene dispositivos registrados."
            }, ensure_ascii=False)
        busqueda = dispositivo.lower().strip()
        dispositivos_seleccionados = []
        for device_doc in device_docs:
            device_data = device_doc.to_dict()
            nombre_device = (
                device_data.get("nombre")
                or device_data.get("modelo")
                or device_doc.id
            )
# Leer entidades registradas de este dispositivo
            entity_docs = list(
                device_doc.reference
                .collection("entidades")
                .stream()
            )
            entidades = [
                entity_doc.to_dict()
                for entity_doc in entity_docs
            ]
# Si el usuario especificó algo, buscar coincidencia
            if busqueda:
                coincide = busqueda in nombre_device.lower()
                if not coincide:
                    for entity in entidades:
                        entity_id = entity.get("entity_id", "")
                        nombre_entidad = entity.get("nombre", "")
                        if (
                            busqueda in entity_id.lower()
                            or busqueda in nombre_entidad.lower()
                        ):
                            coincide = True
                            break
                if not coincide:
                    continue
            dispositivos_seleccionados.append({
                "device_id": device_doc.id,
                "nombre": nombre_device,
                "fabricante": device_data.get("fabricante"),
                "modelo": device_data.get("modelo"),
                "entities": entidades
            })
        if not dispositivos_seleccionados:
            return json.dumps({
                "status": "DEVICE_NOT_FOUND",
                "message": f"No se encontró un dispositivo registrado que coincida con '{dispositivo}'."
            }, ensure_ascii=False)
# 3. Obtener TODOS los estados HA en una sola petición
        response = requests.get(
            f"{ha_url}/api/states",
            headers=headers,
            timeout=5
        )
        if response.status_code in (401, 403):
            return json.dumps({
                "status": "HA_AUTH_ERROR"
            })
        if response.status_code != 200:
            return json.dumps({
                "status": "HA_HTTP_ERROR",
                "http_status": response.status_code
            })
        states = response.json()
# Indexamos por entity_id para búsqueda rápida
        states_by_id = {
            state.get("entity_id"): state
            for state in states
        }
        resultado = []
# 4. Obtener estado LIVE únicamente de entidades registradas
        for device in dispositivos_seleccionados:
            entidades_live = []
            for stored_entity in device["entities"]:
                entity_id = stored_entity.get("entity_id")
                if not entity_id:
                    continue
                live = states_by_id.get(entity_id)
                if not live:
                    entidades_live.append({
                        "entity_id": entity_id,
                        "available": False
                    })
                    continue
                attrs = live.get("attributes", {})
                entidades_live.append({
                    "entity_id": entity_id,
                    "nombre": attrs.get(
                        "friendly_name",
                        stored_entity.get("nombre", entity_id)
                    ),
                    "domain": entity_id.split(".", 1)[0],
                    "device_class": (
                        attrs.get("device_class")
                        or stored_entity.get("device_class")
                    ),
                    "state_class": (
                        attrs.get("state_class")
                        or stored_entity.get("state_class")
                    ),
                    "state": live.get("state"),
                    "unit": attrs.get("unit_of_measurement"),
                    "last_changed": live.get("last_changed"),
                    "last_updated": live.get("last_updated"),
                    "available": live.get("state") != "unavailable"
                })
            resultado.append({
                "device_id": device["device_id"],
                "nombre": device["nombre"],
                "fabricante": device["fabricante"],
                "modelo": device["modelo"],
                "entities": entidades_live
            })
        return json.dumps({
            "status": "SUCCESS",
            "device_count": len(resultado),
            "devices": resultado
        }, ensure_ascii=False, indent=2)
    except requests.exceptions.ConnectionError:
        return json.dumps({
            "status": "HA_UNREACHABLE"
        })
    except requests.exceptions.Timeout:
        return json.dumps({
            "status": "HA_TIMEOUT"
        })
    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
@mcp.tool( description=( "Controla en tiempo real una entidad de Home Assistant perteneciente a un dispositivo registrado por el usuario. Permite encender o apagar entidades compatibles y verifica los permisos mediante dispositivos_v2.") )
def controlar_dispositivo_real_ha(
    chat_id: str,
    entity_id: str,
    accion: str
) -> str:
    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID",
            "message": "Se requiere chat_id."
        }, ensure_ascii=False)
    if not entity_id:
        return json.dumps({
            "status": "MISSING_ENTITY_ID",
            "message": "Se requiere entity_id."
        }, ensure_ascii=False)
    try:
# -----------------------------------------
# 1. Obtener credenciales de Home Assistant
# -----------------------------------------
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({
                "status": error
            }, ensure_ascii=False)
        headers = {
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json"
        }
# -----------------------------------------
# 2. Verificar que la entidad pertenece
#    a un dispositivo registrado en v2
# -----------------------------------------
        registro = _buscar_entidad_registrada(
            chat_id=chat_id,
            entity_id=entity_id
        )
        if not registro:
            return json.dumps({
                "status": "DEVICE_NOT_REGISTERED",
                "message": (
                    f"La entidad '{entity_id}' no pertenece a ningún "
                    "dispositivo registrado por este usuario."
                )
            }, ensure_ascii=False)
# -----------------------------------------
# 3. Interpretar la acción solicitada
# -----------------------------------------
        accion_clean = accion.lower().strip()
        if accion_clean in [
            "apagar",
            "turn_off",
            "off"
        ]:
            service = "turn_off"
        elif accion_clean in [
            "encender",
            "turn_on",
            "on"
        ]:
            service = "turn_on"
        else:
            return json.dumps({
                "status": "INVALID_ACTION",
                "message": (
                    f"La acción '{accion}' no está soportada. "
                    "Utiliza encender o apagar."
                )
            }, ensure_ascii=False)
# -----------------------------------------
# 4. Determinar el dominio automáticamente
# -----------------------------------------
        if "." not in entity_id:
            return json.dumps({
                "status": "INVALID_ENTITY_ID",
                "message": f"entity_id no válido: {entity_id}"
            }, ensure_ascii=False)
        domain = entity_id.split(".", 1)[0]
# Home Assistant decidirá si ese dominio
# soporta realmente turn_on / turn_off.
        service_url = (
            f"{ha_url}/api/services/{domain}/{service}"
        )
# -----------------------------------------
# 5. Ejecutar acción REAL en Home Assistant
# -----------------------------------------
        response = requests.post(
            service_url,
            headers=headers,
            json={
                "entity_id": entity_id
            },
            timeout=5
        )
        if response.status_code in (401, 403):
            return json.dumps({
                "status": "HA_AUTH_ERROR",
                "message": "Home Assistant rechazó las credenciales."
            }, ensure_ascii=False)
        if response.status_code != 200:
            return json.dumps({
                "status": "HA_CONTROL_ERROR",
                "http_status": response.status_code,
                "message": (
                    "Home Assistant no pudo ejecutar la acción solicitada."
                ),
                "details": response.text[:500]
            }, ensure_ascii=False)
# -----------------------------------------
# 6. Consultar el estado REAL después
#    de ejecutar la acción
# -----------------------------------------
        estado_actualizado = _obtener_info_entidad_ha(
            ha_url=ha_url,
            ha_token=ha_token,
            entity_id=entity_id
        )
# -----------------------------------------
# 7. Actualizar snapshot en Firestore v2
# -----------------------------------------
        if estado_actualizado:
            device_id = registro["device_id"]
            entity_ref = (
                db.collection("usuarios")
                .document(str(chat_id))
                .collection("dispositivos_v2")
                .document(device_id)
                .collection("entidades")
                .document(entity_id)
            )
            entity_ref.set(
                estado_actualizado,
                merge=True
            )
            estado_final = estado_actualizado.get(
                "ultimo_estado"
            )
        else:
            estado_final = None
# -----------------------------------------
# 8. Resultado estructurado para el LLM
# -----------------------------------------
        return json.dumps({
            "status": "SUCCESS",
            "device_id": registro["device_id"],
            "entity_id": entity_id,
            "accion": service,
            "estado_actual": estado_final,
            "message": "Acción ejecutada correctamente en Home Assistant."
        }, ensure_ascii=False, indent=2)
    except requests.exceptions.Timeout:
        return json.dumps({
            "status": "HA_TIMEOUT",
            "message": "Home Assistant tardó demasiado en responder."
        }, ensure_ascii=False)
    except requests.exceptions.ConnectionError:
        return json.dumps({
            "status": "HA_UNREACHABLE",
            "message": "No se pudo conectar con Home Assistant."
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
@mcp.tool(
    description=(
        "Controla una entidad de Home Assistant de forma genérica y segura. "
        "La entidad debe existir en el Home Assistant del usuario. "
        "Solo permite acciones explícitamente autorizadas por dominio."
    )
)
def controlar_entidad_ha(
    chat_id: str,
    entity_id: str,
    accion: str,
    parametros: dict | None = None
) -> str:
    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })
    if not entity_id or "." not in entity_id:
        return json.dumps({
            "status": "INVALID_ENTITY_ID"
        })

    parametros = parametros or {}
    if not isinstance(parametros, dict):
        return json.dumps({
            "status": "INVALID_PARAMETERS"
        })

    try:
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({
                "status": error
            }, ensure_ascii=False)

        estado_antes = _obtener_info_entidad_ha(
            ha_url=ha_url,
            ha_token=ha_token,
            entity_id=entity_id
        )
        if not estado_antes:
            return json.dumps({
                "status": "ENTITY_NOT_FOUND",
                "entity_id": entity_id
            }, ensure_ascii=False)

        domain = entity_id.split(".", 1)[0]
        acciones_permitidas = {
            "switch": {"turn_on", "turn_off"},
            "light": {"turn_on", "turn_off"},
            "fan": {"turn_on", "turn_off"},
            "climate": {
                "turn_on",
                "turn_off",
                "set_temperature",
                "set_hvac_mode",
            },
            "cover": {
                "open_cover",
                "close_cover",
                "stop_cover",
            },
            "lock": {"lock", "unlock"},
        }

        if domain not in acciones_permitidas:
            return json.dumps({
                "status": "DOMAIN_NOT_CONTROLLABLE",
                "domain": domain
            }, ensure_ascii=False)

        accion = str(accion).lower().strip()
        accion = {
            "encender": "turn_on",
            "apagar": "turn_off",
            "on": "turn_on",
            "off": "turn_off",
            "abrir": "open_cover",
            "cerrar": "close_cover",
            "bloquear": "lock",
            "desbloquear": "unlock",
        }.get(accion, accion)

        if accion not in acciones_permitidas[domain]:
            return json.dumps({
                "status": "ACTION_NOT_ALLOWED",
                "domain": domain,
                "accion": accion,
                "allowed_actions": sorted(
                    acciones_permitidas[domain]
                )
            }, ensure_ascii=False)

        payload = {
            "entity_id": entity_id
        }
        attrs = estado_antes.get("attributes", {})

        if accion == "set_temperature":
            temperature = parametros.get("temperature")
            if temperature is None:
                return json.dumps({
                    "status": "MISSING_TEMPERATURE"
                })

            try:
                temperature = float(temperature)
            except (TypeError, ValueError):
                return json.dumps({
                    "status": "INVALID_TEMPERATURE"
                })

            min_temp = attrs.get("min_temp")
            max_temp = attrs.get("max_temp")

            if (
                min_temp is not None
                and temperature < float(min_temp)
            ) or (
                max_temp is not None
                and temperature > float(max_temp)
            ):
                return json.dumps({
                    "status": "TEMPERATURE_OUT_OF_RANGE",
                    "temperature": temperature,
                    "min_temp": min_temp,
                    "max_temp": max_temp
                }, ensure_ascii=False)

            payload["temperature"] = temperature

        elif accion == "set_hvac_mode":
            hvac_mode = parametros.get("hvac_mode")
            if not hvac_mode:
                return json.dumps({
                    "status": "MISSING_HVAC_MODE"
                })

            hvac_mode = str(hvac_mode).lower().strip()
            supported_modes = attrs.get("hvac_modes", [])

            if (
                supported_modes
                and hvac_mode not in supported_modes
            ):
                return json.dumps({
                    "status": "HVAC_MODE_NOT_SUPPORTED",
                    "hvac_mode": hvac_mode,
                    "supported_modes": supported_modes
                }, ensure_ascii=False)

            payload["hvac_mode"] = hvac_mode

        headers = {
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json"
        }
        response = requests.post(
            f"{ha_url}/api/services/{domain}/{accion}",
            headers=headers,
            json=payload,
            timeout=5
        )

        if response.status_code in (401, 403):
            return json.dumps({
                "status": "HA_AUTH_ERROR"
            })
        if response.status_code != 200:
            return json.dumps({
                "status": "HA_CONTROL_ERROR",
                "http_status": response.status_code,
                "details": response.text[:500]
            }, ensure_ascii=False)

        estado_despues = _obtener_info_entidad_ha(
            ha_url=ha_url,
            ha_token=ha_token,
            entity_id=entity_id
        )

        return json.dumps({
            "status": "SUCCESS",
            "entity_id": entity_id,
            "domain": domain,
            "accion": accion,
            "parameters": parametros,
            "before": estado_antes,
            "after": estado_despues
        }, ensure_ascii=False, indent=2)

    except requests.exceptions.Timeout:
        return json.dumps({
            "status": "HA_TIMEOUT"
        })
    except requests.exceptions.ConnectionError:
        return json.dumps({
            "status": "HA_UNREACHABLE"
        })
    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)

@mcp.tool(
    name="iniciar_medicion_consumo",
    description=(
        "Inicia o verifica una sesión persistente de medición de consumo. "
        "DEBE utilizarse cada vez que el usuario pida comenzar una medición, "
        "incluso si la conversación indica que ya había una sesión anterior. "
        "La memoria conversacional NO permite saber si una medición sigue activa. "
        "Si ya existe realmente una sesión para el mismo sensor devuelve "
        "ALREADY_MEASURING; si no existe crea una nueva y devuelve "
        "MEASUREMENT_STARTED. "
        "power_entity_id debe medir potencia en W o kW. "
        "No enciende ni apaga dispositivos."
    )
)
def iniciar_medicion_consumo(
    chat_id: str,
    power_entity_id: str,
    nombre_tarea: str = "Medición de consumo",
    modo: str | None = None,
    start_threshold_w: float = 5.0,
    finish_threshold_w: float = 3.0,
    finish_persistence_minutes: float = 5.0
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not power_entity_id or "." not in power_entity_id:
        return json.dumps({
            "status": "INVALID_ENTITY_ID"
        })

    try:
        start_threshold_w = float(start_threshold_w)
        finish_threshold_w = float(finish_threshold_w)
        finish_persistence_minutes = float(
            finish_persistence_minutes
        )

    except (TypeError, ValueError):
        return json.dumps({
            "status": "INVALID_THRESHOLDS"
        })

    if (
        start_threshold_w <= finish_threshold_w
        or finish_threshold_w < 0
        or finish_persistence_minutes <= 0
    ):
        return json.dumps({
            "status": "INVALID_THRESHOLDS",
            "message": (
                "start_threshold_w debe ser mayor que "
                "finish_threshold_w."
            )
        }, ensure_ascii=False)

    try:
        ha_url, ha_token, error = (
            _obtener_credenciales_ha(chat_id)
        )

        if error:
            return json.dumps({
                "status": error
            })

        headers = {
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json"
        }

        response = requests.get(
            f"{ha_url}/api/states/{power_entity_id}",
            headers=headers,
            timeout=5
        )

        if response.status_code in (401, 403):
            return json.dumps({
                "status": "HA_AUTH_ERROR"
            })

        if response.status_code == 404:
            return json.dumps({
                "status": "ENTITY_NOT_FOUND",
                "entity_id": power_entity_id
            })

        if response.status_code != 200:
            return json.dumps({
                "status": "HA_HTTP_ERROR",
                "http_status": response.status_code
            })

        state = response.json()

        raw_value = state.get("state")
        attrs = state.get("attributes", {})

        if raw_value in {
            "unknown",
            "unavailable",
            None
        }:
            return json.dumps({
                "status": "POWER_SENSOR_UNAVAILABLE",
                "entity_id": power_entity_id
            })

        try:
            power_value = float(raw_value)

        except (TypeError, ValueError):
            return json.dumps({
                "status": "INVALID_POWER_VALUE",
                "value": raw_value
            })

        unit = attrs.get(
            "unit_of_measurement"
        )

        device_class = attrs.get(
            "device_class"
        )

        if (
            device_class != "power"
            and unit not in {"W", "kW"}
        ):
            return json.dumps({
                "status": "NOT_POWER_SENSOR",
                "entity_id": power_entity_id,
                "device_class": device_class,
                "unit": unit
            }, ensure_ascii=False)

        if unit == "kW":
            power_w = power_value * 1000.0
        else:
            power_w = power_value

        measurements_ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("mediciones_consumo")
        )

        for existing_doc in measurements_ref.stream():

            existing = existing_doc.to_dict()

            if (
                existing.get("power_entity_id")
                == power_entity_id
                and existing.get("status") in {
                    "waiting_for_start",
                    "active"
                }
            ):
                return json.dumps({
                    "status": "ALREADY_MEASURING",
                    "measurement_id": existing.get(
                        "measurement_id",
                        existing_doc.id
                    ),
                    "measurement_status": existing.get(
                        "status"
                    )
                }, ensure_ascii=False)

        measurement_id = str(
            uuid.uuid4()
        )

        now = datetime.now(
            timezone.utc
        )

        now_iso = now.isoformat()

        if power_w >= start_threshold_w:

            measurement_status = "active"
            active_started_at = now_iso
            peak_power_w = power_w

        else:

            measurement_status = (
                "waiting_for_start"
            )

            active_started_at = None
            peak_power_w = 0.0

        measurement_data = {
            "measurement_id": measurement_id,
            "chat_id": str(chat_id),

            "power_entity_id":
                power_entity_id,

            "power_entity_name":
                attrs.get(
                    "friendly_name",
                    power_entity_id
                ),

            "nombre_tarea":
                nombre_tarea,

            "modo":
                modo,

            "status":
                measurement_status,

            "created_at":
                now_iso,

            "active_started_at":
                active_started_at,

            "finished_at":
                None,

            "last_sample_at":
                now_iso,

            "last_power_w":
                power_w,

            "peak_power_w":
                peak_power_w,

            "energy_wh":
                0.0,

            "energy_kwh":
                0.0,

            "cost_eur":
                None,

            "below_finish_since":
                None,

            "start_threshold_w":
                start_threshold_w,

            "finish_threshold_w":
                finish_threshold_w,

            "finish_persistence_minutes":
                finish_persistence_minutes,

            "source":
                "mcp_energy_measurement"
        }

        measurements_ref.document(
            measurement_id
        ).set(
            measurement_data
        )

        _register_active_measurement(
            chat_id,
            measurement_id
        )

        return json.dumps({
            "status":
                "MEASUREMENT_STARTED",

            "measurement_id":
                measurement_id,

            "measurement_status":
                measurement_status,

            "power_entity_id":
                power_entity_id,

            "power_w":
                round(power_w, 3),

            "nombre_tarea":
                nombre_tarea,

            "modo":
                modo,

            "message":
                "Sesión de medición "
                "iniciada correctamente."

        }, ensure_ascii=False, indent=2)

    except requests.exceptions.Timeout:
        return json.dumps({
            "status": "HA_TIMEOUT"
        })

    except requests.exceptions.ConnectionError:
        return json.dumps({
            "status": "HA_UNREACHABLE"
        })

    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
_active_measurements = {}
_measurements_lock = threading.Lock()


def _register_active_measurement(
    chat_id: str,
    measurement_id: str
):
    with _measurements_lock:
        _active_measurements[
            measurement_id
        ] = str(chat_id)


def _remove_active_measurement(
    measurement_id: str
):
    with _measurements_lock:
        _active_measurements.pop(
            measurement_id,
            None
        )


def _load_active_measurements():
    try:
        docs = db.collection_group(
            "mediciones_consumo"
        ).stream()

        with _measurements_lock:
            for doc in docs:
                data = doc.to_dict()

                if data.get("status") not in {
                    "waiting_for_start",
                    "active"
                }:
                    continue

                measurement_id = data.get(
                    "measurement_id",
                    doc.id
                )

                chat_id = data.get(
                    "chat_id"
                )

                if (
                    measurement_id
                    and chat_id
                ):
                    _active_measurements[
                        measurement_id
                    ] = str(chat_id)

    except Exception as e:
        print(
            "Error cargando mediciones activas:",
            e
        )


def _read_power_w(
    chat_id: str,
    entity_id: str
):
    ha_url, ha_token, error = (
        _obtener_credenciales_ha(
            chat_id
        )
    )

    if error:
        return None

    headers = {
        "Authorization":
            f"Bearer {ha_token}"
    }

    try:
        response = requests.get(
            f"{ha_url}/api/states/"
            f"{entity_id}",
            headers=headers,
            timeout=5
        )

        if response.status_code != 200:
            return None

        data = response.json()

        value = data.get("state")
        attrs = data.get(
            "attributes",
            {}
        )

        if value in {
            None,
            "unknown",
            "unavailable"
        }:
            return None

        value = float(value)

        unit = attrs.get(
            "unit_of_measurement"
        )

        if unit == "kW":
            value *= 1000.0

        return value

    except Exception:
        return None

def _notificar_medicion_completada(
    chat_id: str,
    measurement_id: str,
    data: dict,
    energy_kwh: float,
    cost_eur: float,
    peak_power_w: float,
    finished_at: datetime
):
    if not MEASUREMENT_COMPLETED_URL:
        print(
            "[MEASUREMENT] "
            "Falta MEASUREMENT_COMPLETED_URL."
        )
        return False

    duration_minutes = 0.0

    active_started_raw = data.get(
        "active_started_at"
    )

    if active_started_raw:
        try:
            active_started = datetime.fromisoformat(
                active_started_raw.replace(
                    "Z",
                    "+00:00"
                )
            )

            duration_minutes = max(
                0.0,
                (
                    finished_at -
                    active_started
                ).total_seconds() / 60.0
            )

        except Exception:
            duration_minutes = 0.0

    payload = {
        "chat_id":
            str(chat_id),

        "measurement_id":
            measurement_id,

        "nombre_tarea":
            data.get(
                "nombre_tarea",
                "Medición de consumo"
            ),

        "modo":
            data.get("modo"),

        "energy_kwh":
            energy_kwh,

        "cost_eur":
            cost_eur,

        "peak_power_w":
            peak_power_w,

        "duration_minutes":
            duration_minutes
    }

    try:
        response = requests.post(
            MEASUREMENT_COMPLETED_URL,
            json=payload,
            timeout=5
        )

        if response.status_code not in (
            200,
            201
        ):
            print(
                "[MEASUREMENT] "
                "Error notificando finalización:",
                response.status_code,
                response.text
            )
            return False

        print(
            "[MEASUREMENT] "
            f"{measurement_id} "
            "notificado por Telegram."
        )

        return True

    except Exception as e:
        print(
            "[MEASUREMENT] "
            "Error enviando webhook:",
            e
        )

        return False
SPAIN_TZ = ZoneInfo("Europe/Madrid")

_pvpc_price_cache = {}
_pvpc_price_cache_lock = threading.Lock()


def _obtener_precio_para_instante(
    chat_id: str,
    instante_utc: datetime
):
    try:
        user_doc = (
            db.collection("usuarios")
            .document(str(chat_id))
            .get()
        )

        if not user_doc.exists:
            return None

        user_data = user_doc.to_dict()

        config = user_data.get(
            "electricity_config"
        )

        if isinstance(config, dict):
            contract_type = config.get(
                "contract_type"
            )
        elif isinstance(config, str):
            contract_type = config
        else:
            return None

        # -------------------------
        # Mercado Libre
        # -------------------------

        if contract_type == "MERCADO_LIBRE":

            if not isinstance(config, dict):
                return None

            rate = config.get(
                "fixed_rate_kwh"
            )

            if rate is None:
                return None

            return float(rate)

        # -------------------------
        # PVPC
        # -------------------------

        if contract_type != "PVPC":
            return None

        local_dt = instante_utc.astimezone(
            SPAIN_TZ
        )

        date_key = (
            local_dt.date().isoformat()
        )

        cache_key = (
            str(chat_id),
            date_key
        )

        with _pvpc_price_cache_lock:
            cached = _pvpc_price_cache.get(
                cache_key
            )

        if cached is None:

            token = os.getenv(
                "ESIOS_API_KEY"
            )

            if not token:
                return None

            headers = {
                "Accept":
                    "application/json; "
                    "application/vnd.esios-api-v1+json",

                "Content-Type":
                    "application/json",

                "x-api-key":
                    token
            }

            params = {
                "start_date":
                    f"{date_key}T00:00",

                "end_date":
                    f"{date_key}T23:59"
            }

            response = requests.get(
                "https://api.esios.ree.es/"
                "indicators/1001",
                params=params,
                headers=headers,
                timeout=10
            )

            if response.status_code != 200:
                return None

            values = (
                response.json()
                .get("indicator", {})
                .get("values", [])
            )

            prices = {}

            for value in values:

                if value.get("geo_id") != 8741:
                    continue

                raw_datetime = value.get(
                    "datetime"
                )

                raw_price = value.get(
                    "value"
                )

                if (
                    raw_datetime is None
                    or raw_price is None
                ):
                    continue

                try:
                    price_dt = (
                        datetime.fromisoformat(
                            raw_datetime.replace(
                                "Z",
                                "+00:00"
                            )
                        )
                        .astimezone(SPAIN_TZ)
                    )

                    prices[
                        price_dt.hour
                    ] = (
                        float(raw_price)
                        / 1000.0
                    )

                except Exception:
                    continue

            if not prices:
                return None

            with _pvpc_price_cache_lock:
                _pvpc_price_cache[
                    cache_key
                ] = prices

            cached = prices

        return cached.get(
            local_dt.hour
        )

    except Exception as e:
        print(
            "[MEASUREMENT] "
            "Error obteniendo precio:",
            e
        )

        return None



def _process_measurement_sample(
    chat_id: str,
    measurement_id: str
):
    ref = (
        db.collection("usuarios")
        .document(str(chat_id))
        .collection("mediciones_consumo")
        .document(measurement_id)
    )

    doc = ref.get()

    if not doc.exists:
        _remove_active_measurement(
            measurement_id
        )
        return

    data = doc.to_dict()

    status = data.get("status")

    if status not in {
        "waiting_for_start",
        "active"
    }:
        _remove_active_measurement(
            measurement_id
        )
        return

    entity_id = data.get(
        "power_entity_id"
    )

    if not entity_id:
        return

    power_w = _read_power_w(
        chat_id,
        entity_id
    )

    if power_w is None:
        return

    now = datetime.now(
        timezone.utc
    )

    now_iso = now.isoformat()

    start_threshold = float(
        data.get(
            "start_threshold_w",
            5.0
        )
    )

    finish_threshold = float(
        data.get(
            "finish_threshold_w",
            3.0
        )
    )

    persistence_minutes = float(
        data.get(
            "finish_persistence_minutes",
            5.0
        )
    )

    # -----------------------------
    # Waiting for appliance start
    # -----------------------------

    if status == "waiting_for_start":

        update = {
            "last_power_w":
                power_w,

            "last_sample_at":
                now_iso
        }

        if power_w >= start_threshold:

            update.update({
                "status":
                    "active",

                "active_started_at":
                    now_iso,

                "peak_power_w":
                    power_w,

                "below_finish_since":
                    None
            })

            print(
                f"[MEASUREMENT] "
                f"{measurement_id} ACTIVE "
                f"at {power_w:.1f} W"
            )

        ref.set(
            update,
            merge=True
        )

        return

    # -----------------------------
    # Active measurement
    # -----------------------------

    previous_power = float(
        data.get(
            "last_power_w",
            power_w
        )
    )

    previous_time_raw = data.get(
        "last_sample_at"
    )

    try:
        previous_time = (
            datetime.fromisoformat(
                previous_time_raw.replace(
                    "Z",
                    "+00:00"
                )
            )
        )

    except Exception:
        previous_time = now

    elapsed_seconds = max(
        0.0,
        (
            now -
            previous_time
        ).total_seconds()
    )

    # Trapezoidal integration:
    # average power × elapsed time
    interval_wh = (
        (
            previous_power +
            power_w
        )
        / 2.0
        *
        elapsed_seconds
        / 3600.0
    )

    total_wh = (
        float(
            data.get(
                "energy_wh",
                0.0
            )
        )
        +
        interval_wh
    )

    interval_kwh = (
        interval_wh / 1000.0
    )

    midpoint_utc = (
        previous_time
        +
        (
            now - previous_time
        ) / 2
    )

    price_eur_kwh = (
        _obtener_precio_para_instante(
            chat_id,
            midpoint_utc
        )
    )

    previous_cost = float(
        data.get("cost_eur")
        or 0.0
    )

    if price_eur_kwh is not None:

        interval_cost_eur = (
            interval_kwh
            *
            price_eur_kwh
        )

        total_cost_eur = (
            previous_cost
            +
            interval_cost_eur
        )

    else:

        total_cost_eur = (
            previous_cost
        )

    peak_power = max(
        float(
            data.get(
                "peak_power_w",
                0.0
            )
        ),
        power_w
    )

    below_since_raw = data.get(
        "below_finish_since"
    )

    below_since = None

    if below_since_raw:
        try:
            below_since = (
                datetime.fromisoformat(
                    below_since_raw.replace(
                        "Z",
                        "+00:00"
                    )
                )
            )
        except Exception:
            below_since = None

    completed = False

    if power_w <= finish_threshold:

        if below_since is None:
            below_since = now

        low_seconds = (
            now -
            below_since
        ).total_seconds()

        if (
            low_seconds >=
            persistence_minutes * 60.0
        ):
            completed = True

    else:
        below_since = None

    update = {
        "last_power_w":
            power_w,

        "last_sample_at":
            now_iso,

        "peak_power_w":
            peak_power,

        "energy_wh":
            total_wh,

        "energy_kwh":
            total_wh / 1000.0,

        "cost_eur":
            total_cost_eur,

        "last_price_eur_kwh":
            price_eur_kwh,

        "below_finish_since":
            (
                below_since.isoformat()
                if below_since
                else None
            )
    }

    if completed:

        update.update({
            "status":
                "completed",

            "finished_at":
                now_iso
        })

        print(
            f"[MEASUREMENT] "
            f"{measurement_id} COMPLETED "
            f"{total_wh / 1000.0:.4f} kWh"
        )

    ref.set(
        update,
        merge=True
    )

    if completed:

        notification_sent = (
            _notificar_medicion_completada(
                chat_id=chat_id,
                measurement_id=measurement_id,
                data=data,
                energy_kwh=total_wh / 1000.0,
                cost_eur=total_cost_eur,
                peak_power_w=peak_power,
                finished_at=now
            )
        )

        ref.set({
            "notification_status":
                (
                    "sent"
                    if notification_sent
                    else "failed"
                ),

            "notified_at":
                (
                    now_iso
                    if notification_sent
                    else None
            )
        }, merge=True)

    _remove_active_measurement(
        measurement_id
    )


def _measurement_monitor_loop():
    print(
        "[MEASUREMENT] "
        "Monitor energético iniciado."
    )

    _load_active_measurements()

    while True:

        with _measurements_lock:
            active = dict(
                _active_measurements
            )

        for (
            measurement_id,
            chat_id
        ) in active.items():

            try:
                _process_measurement_sample(
                    chat_id,
                    measurement_id
                )

            except Exception as e:
                print(
                    "[MEASUREMENT] Error:",
                    measurement_id,
                    e
                )

        time.sleep(10)

@mcp.tool(description="Elimina o desvincula un dispositivo del perfil del usuario en la base de datos.")
def desvincular_dispositivo_usuario(chat_id: str, entity_id: str) -> str:
    """

    Elimina la referencia del dispositivo en la colección del usuario en Firestore.

    """
    if not chat_id:
        return "Error: Se requiere chat_id."
    doc_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos").document(entity_id)
    if not doc_ref.get().exists:
        return f"El dispositivo '{entity_id}' no existe en tu lista."
    doc_ref.delete()
    return f"✅ El dispositivo '{entity_id}' ha sido eliminado de tu lista de dispositivos en la aplicación."
@mcp.tool(description=(
        "Registra un dispositivo físico completo de Home Assistant. Recibe cualquier entity_id perteneciente al dispositivo, descubre automáticamente todas sus entidades y guarda su estructura y metadatos." ))
def registrar_dispositivo_completo_ha(
    chat_id: str,
    entity_id: str
) -> str:
    try:
        if not chat_id:
            return json.dumps({
                "status": "MISSING_CHAT_ID"
            })
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({
                "status": error
            })
# 1. Resolver el dispositivo físico
        device = _descubrir_dispositivo_desde_entity_id(
            ha_url,
            ha_token,
            entity_id
        )
        device_id = device["device_id"]
# 2. Documento del dispositivo físico
        device_ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("dispositivos_v2")
            .document(device_id)
        )
        device_ref.set({
            "ha_device_id": device_id,
            "nombre": device.get("name"),
            "fabricante": device.get("manufacturer"),
            "modelo": device.get("model"),
            "sw_version": device.get("sw_version"),
            "hw_version": device.get("hw_version"),
# Contexto espacial
            "area_id": device.get("area_id"),
            "area_name": device.get("area_name"),
            "ultima_sincronizacion": datetime.now().isoformat(),
            "numero_entidades": len(device.get("entities", [])),
        }, merge=True)
# 3. Descubrir TODAS las entidades del mismo dispositivo
        entidades_guardadas = []
        for sibling_entity_id in device.get("entities", []):
            info = _obtener_info_entidad_ha(
                ha_url,
                ha_token,
                sibling_entity_id
            )
            if not info:
                continue
            entity_ref = (
                device_ref
                .collection("entidades")
                .document(sibling_entity_id)
            )
            entity_ref.set(info, merge=True)
            entidades_guardadas.append({
                "entity_id": sibling_entity_id,
                "domain": info.get("domain"),
                "device_class": info.get("device_class"),
                "unit": info.get("unit"),
            })
        return json.dumps({
            "status": "SUCCESS",
            "device_id": device_id,
            "nombre": device.get("name"),
            "fabricante": device.get("manufacturer"),
            "modelo": device.get("model"),
            "entity_count": len(entidades_guardadas),
            "entities": entidades_guardadas,
            "area_id": device.get("area_id"),
            "area_name": device.get("area_name"),
        }, ensure_ascii=False, indent=2)
    except PermissionError as e:
        return json.dumps({
            "status": "HA_AUTH_ERROR",
            "message": str(e)
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
def _obtener_credenciales_ha(chat_id: str):
    user_doc = (
        db.collection("usuarios")
        .document(str(chat_id))
        .get()
    )
    if not user_doc.exists:
        return None, None, "USER_NOT_FOUND"
    data = user_doc.to_dict()
    ha_url = data.get("ha_url")
    ha_token = data.get("ha_token")
    if not ha_url or not ha_token:
        return None, None, "HA_CREDENTIALS_MISSING"
    return ha_url.rstrip("/"), ha_token, None
def _descubrir_dispositivo_desde_entity_id(
    ha_url: str,
    ha_token: str,
    entity_id: str
):
    if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", entity_id):
        raise ValueError("entity_id no válido")
    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json",
    }
    template = f"""
    {{% set e = "{entity_id}" %}}
    {{% set d = device_id(e) %}}
    {{{{
        {{
            "device_id": d,
            "name": device_name(d) if d else none,
            "manufacturer": device_attr(d, "manufacturer") if d else none,
            "model": device_attr(d, "model") if d else none,
            "sw_version": device_attr(d, "sw_version") if d else none,
            "hw_version": device_attr(d, "hw_version") if d else none,
            "area_id": area_id(e) if area_id(e) else (area_id(d) if d else none),
            "area_name": area_name(e) if area_name(e) else (area_name(d) if d else none),
            "entities": device_entities(d) if d else []
        }}
        | to_json
    }}}}
    """
    res = requests.post(
        f"{ha_url}/api/template",
        headers=headers,
        json={"template": template},
        timeout=5,
    )
    if res.status_code in (401, 403):
        raise PermissionError("Home Assistant rechazó el token.")
    if res.status_code != 200:
        raise RuntimeError(
            f"Home Assistant respondió HTTP {res.status_code}: {res.text}"
        )
    data = json.loads(res.text)
    if not data.get("device_id"):
        raise ValueError(
            f"La entidad '{entity_id}' no está asociada "
            "a un dispositivo de Home Assistant."
        )
    return data
def _obtener_info_entidad_ha(
    ha_url: str,
    ha_token: str,
    entity_id: str
):
    headers = {
        "Authorization": f"Bearer {ha_token}",
        "Content-Type": "application/json",
    }
    res = requests.get(
        f"{ha_url}/api/states/{entity_id}",
        headers=headers,
        timeout=3,
    )
    if res.status_code != 200:
        return None
    item = res.json()
    attrs = item.get("attributes", {})
    return {
        "entity_id": entity_id,
        "domain": entity_id.split(".", 1)[0],
        "nombre": attrs.get("friendly_name", entity_id),
# Semántica estándar de Home Assistant
        "device_class": attrs.get("device_class"),
        "state_class": attrs.get("state_class"),
        "unit": attrs.get("unit_of_measurement"),
        "entity_category": attrs.get("entity_category"),
# Solo una instantánea; HA sigue siendo la fuente real
        "ultimo_estado": item.get("state"),
        "last_changed": item.get("last_changed"),
        "last_updated": item.get("last_updated"),
# Guardamos también los atributos que HA publique.
# Así no diseñamos campos específicos para cada fabricante.
        "attributes": attrs,
    }
def _buscar_entidad_registrada(chat_id: str, entity_id: str):
    """

    Comprueba si una entity_id pertenece a algún dispositivo físico

    registrado por el usuario en dispositivos_v2.

    """
    devices_ref = (
        db.collection("usuarios")
        .document(str(chat_id))
        .collection("dispositivos_v2")
    )
    for device_doc in devices_ref.stream():
        entity_doc = (
            device_doc.reference
            .collection("entidades")
            .document(entity_id)
            .get()
        )
        if entity_doc.exists:
            return {
                "device_id": device_doc.id,
                "device": device_doc.to_dict(),
                "entity": entity_doc.to_dict()
            }
    return None
def obtener_contexto_hogar(chat_id: str) -> str:
    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })
    try:
# -----------------------------------------
# 1. Credenciales Home Assistant
# -----------------------------------------
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({
                "status": error
            })
        headers = {
            "Authorization": f"Bearer {ha_token}",
            "Content-Type": "application/json"
        }
# -----------------------------------------
# 2. Obtener TODOS los estados HA
#    en una sola petición
# -----------------------------------------
        response = requests.get(
            f"{ha_url}/api/states",
            headers=headers,
            timeout=5
        )
        if response.status_code in (401, 403):
            return json.dumps({
                "status": "HA_AUTH_ERROR"
            })
        if response.status_code != 200:
            return json.dumps({
                "status": "HA_HTTP_ERROR",
                "http_status": response.status_code
            })
        states = response.json()
        states_by_id = {
            item.get("entity_id"): item
            for item in states
        }
# -----------------------------------------
# 3. Obtener dispositivos registrados
# -----------------------------------------
        devices_ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("dispositivos_v2")
        )
        device_docs = list(devices_ref.stream())
        if not device_docs:
            return json.dumps({
                "status": "NO_REGISTERED_DEVICES",
                "message": "El usuario no tiene dispositivos registrados."
            }, ensure_ascii=False)
        dispositivos = []
# Dominios útiles para conocer el estado del hogar.
# Son conceptos estándar de Home Assistant,
# NO dispositivos/fabricantes concretos.
        dominios_contexto = {
            "sensor",
            "binary_sensor",
            "switch",
            "light",
            "climate",
            "fan",
            "cover",
            "lock",
            "media_player"
        }
# -----------------------------------------
# 4. Construir contexto únicamente con
#    dispositivos autorizados/registrados
# -----------------------------------------
        for device_doc in device_docs:
            device_data = device_doc.to_dict()
            entity_docs = list(
                device_doc.reference
                .collection("entidades")
                .stream()
            )
            entidades_contexto = []
            for entity_doc in entity_docs:
                stored = entity_doc.to_dict()
                entity_id = stored.get("entity_id")
                if not entity_id:
                    continue
                live = states_by_id.get(entity_id)
                if not live:
                    continue
                domain = entity_id.split(".", 1)[0]
# Evitar firmware, botones, etc. en el contexto habitual.
                if domain not in dominios_contexto:
                    continue
                attrs = live.get("attributes", {})
# Evitar configuración/diagnóstico no relevante
# para el razonamiento normal.
                if attrs.get("entity_category") in [
                    "config",
                    "diagnostic"
                ]:
                    continue
                entidades_contexto.append({
                    "entity_id": entity_id,
                    "nombre": attrs.get(
                        "friendly_name",
                        stored.get("nombre", entity_id)
                    ),
                    "domain": domain,
# Semántica genérica de Home Assistant
                    "device_class": (
                        attrs.get("device_class")
                        or stored.get("device_class")
                    ),
                    "state_class": (
                        attrs.get("state_class")
                        or stored.get("state_class")
                    ),
# Estado REAL
                    "state": live.get("state"),
                    "unit": attrs.get("unit_of_measurement"),
                    "available": (
                        live.get("state") not in
                        ["unavailable", "unknown"]
                    ),
                    "last_changed": live.get("last_changed"),
                    "last_updated": live.get("last_updated")
                })
            dispositivos.append({
                "device_id": device_doc.id,
                "nombre": (
                    device_data.get("nombre")
                    or device_data.get("modelo")
                    or device_doc.id
                ),
                "fabricante": device_data.get("fabricante"),
                "modelo": device_data.get("modelo"),
                "area_id": device_data.get("area_id"),
                "area_name": device_data.get("area_name"),
                "entities": entidades_contexto
            })
# -----------------------------------------
# 5. Resultado compacto para el LLM
# -----------------------------------------
# Entidades controlables de HA que no pertenecen
# a un dispositivo físico registrado en Firestore.
        entity_ids_registrados = {
            entity["entity_id"]
            for device in dispositivos
            for entity in device.get("entities", [])
            if entity.get("entity_id")
        }
        dominios_controlables = {
            "climate",
            "switch",
            "light",
            "fan",
            "cover",
            "lock",
        }
        for live in states:
            entity_id = live.get("entity_id")
            if not entity_id:
                continue
            if entity_id in entity_ids_registrados:
                continue
            domain = entity_id.split(".", 1)[0]
            if domain not in dominios_controlables:
                continue
            attrs = live.get("attributes", {})
            if attrs.get("entity_category") in {
                "config",
                "diagnostic",
            }:
                continue
            dispositivos.append({
                "device_id": None,
                "nombre": attrs.get(
                    "friendly_name",
                    entity_id
                ),
                "fabricante": None,
                "modelo": None,
                "area_id": None,
                "area_name": None,
                "entities": [
                    {
                        "entity_id": entity_id,
                        "nombre": attrs.get(
                            "friendly_name",
                            entity_id
                        ),
                        "domain": domain,
                        "device_class": attrs.get(
                            "device_class"
                        ),
                        "state_class": attrs.get(
                            "state_class"
                        ),
                        "state": live.get("state"),
                        "unit": attrs.get(
                            "unit_of_measurement"
                        ),
                        "available": (
                            live.get("state")
                            not in {
                                "unknown",
                                "unavailable",
                            }
                        ),
                        "last_changed": live.get(
                            "last_changed"
                        ),
                        "last_updated": live.get(
                            "last_updated"
                        ),
                        "attributes": attrs,
                    }
                ],
            })
        return json.dumps({
            "status": "SUCCESS",
            "timestamp": datetime.now().isoformat(),
            "device_count": len(dispositivos),
            "devices": dispositivos
        }, ensure_ascii=False, indent=2)
    except requests.exceptions.Timeout:
        return json.dumps({
            "status": "HA_TIMEOUT"
        })
    except requests.exceptions.ConnectionError:
        return json.dumps({
            "status": "HA_UNREACHABLE"
        })
    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
@mcp.tool( description=( "Herramienta PRINCIPAL para obtener el contexto actual del hogar. "
        "Devuelve información semántica normalizada y organizada por habitaciones "
        "para uso INTERNO del razonamiento del agente. "
        "NO debes reproducir literalmente su JSON ni enumerar todas sus observaciones. "
        "A partir del resultado, genera para el usuario un resumen breve centrado "
        "únicamente en energía, confort, ocupación y situaciones destacables."))
def obtener_contexto_normalizado_hogar(chat_id: str) -> str:
    try:
# Reutilizamos tu herramienta actual
        raw_result = obtener_contexto_hogar(chat_id)
        if isinstance(raw_result, str):
            raw = json.loads(raw_result)
        else:
            raw = raw_result
        if raw.get("status") != "SUCCESS":
            return json.dumps(
                raw,
                ensure_ascii=False,
                indent=2
            )
        areas = {}
        observaciones_sin_area = []
        for device in raw.get("devices", []):
            area_id = device.get("area_id")
            area_name = device.get("area_name")
            device_info = {
                "device_name": device.get("nombre")
            }
            observaciones = []
            for entity in device.get("entities", []):
                normalized = _normalizar_entidad_contexto(entity)
# Capacidades relevantes para comprender normalmente
# el estado energético y ambiental del hogar.
                capacidades_contexto = {
                    "occupancy",
                    "temperature",
                    "humidity",
                    "co2",
                    "pm25",
                    "illuminance",
                    "power",
                    "climate",
                }
# Las capacidades desconocidas o puramente técnicas
# no se envían al contexto habitual del LLM.
                if normalized.get("capability") not in capacidades_contexto:
                    continue
                normalized["device"] = device_info
                observaciones.append(normalized)
            if area_id or area_name:
                key = area_id or area_name
                if key not in areas:
                    areas[key] = {
                        "area_id": area_id,
                        "area_name": area_name,
                        "observations": []
                    }
                areas[key]["observations"].extend(
                    observaciones
                )
            else:
                observaciones_sin_area.extend(
                    observaciones
                )
        return json.dumps({
            "status": "SUCCESS",
            "timestamp": raw.get("timestamp"),
            "areas": list(areas.values()),
            "unassigned": observaciones_sin_area
        }, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
@mcp.tool(
    description=( "Consulta los próximos eventos del calendario para aportar contexto temporal al razonamiento. La información del calendario es contexto y no debe tratarse como prueba física de ocupación." )
)
def consultar_contexto_calendario() -> str:
    if not CALENDAR_CONTEXT_URL:
        return json.dumps({
            "status": "CONFIG_ERROR",
            "message": (
                "Falta CALENDAR_CONTEXT_URL."
            )
        }, ensure_ascii=False)
    try:
        response = requests.post(
            CALENDAR_CONTEXT_URL,
            json={},
            timeout=15
        )
    except requests.exceptions.Timeout:
        return json.dumps({
            "status": "TIMEOUT",
            "message": (
                "El servicio de calendario "
                "tardó demasiado en responder."
            )
        }, ensure_ascii=False)
    except requests.exceptions.ConnectionError:
        return json.dumps({
            "status": "UNREACHABLE",
            "message": (
                "No se pudo contactar "
                "con el servicio de calendario."
            )
        }, ensure_ascii=False)
    except requests.exceptions.RequestException as e:
        return json.dumps({
            "status": "REQUEST_ERROR",
            "message": str(e)
        }, ensure_ascii=False)
    if response.status_code != 200:
        return json.dumps({
            "status": "HTTP_ERROR",
            "http_status": response.status_code,
            "message": response.text[:500]
        }, ensure_ascii=False)
    try:
        data = response.json()
    except ValueError:
        return json.dumps({
            "status": "INVALID_RESPONSE",
            "message": (
                "El servicio de calendario "
                "no devolvió JSON válido."
            )
        }, ensure_ascii=False)
    calendar_context = data.get(
        "calendar_context"
    )
    if not isinstance(
        calendar_context,
dict
    ):
        return json.dumps({
            "status": "INVALID_RESPONSE",
            "message": (
                "Falta calendar_context "
                "en la respuesta."
            )
        }, ensure_ascii=False)
    return json.dumps({
        "status": "SUCCESS",
        "calendar_context": calendar_context
    }, ensure_ascii=False, indent=2)
@mcp.tool(
    description=(
        "Programa una acción futura sobre una entidad de Home Assistant. "
        "Puede programarse después de un número de minutos o para una "
        "fecha y hora absoluta. No ejecuta la acción inmediatamente."
    )
)
def programar_accion_ha(
    chat_id: str,
    entity_id: str,
    accion: str,
    timing_type: str,
    parametros: dict | None = None,
    delay_minutes: float | None = None,
    execute_at: str | None = None
) -> str:

    if not SCHEDULE_ACTION_URL:
        return json.dumps({
            "status": "CONFIG_ERROR",
            "message": "Falta SCHEDULE_ACTION_URL."
        }, ensure_ascii=False)

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not entity_id:
        return json.dumps({
            "status": "MISSING_ENTITY_ID"
        })

    if not accion:
        return json.dumps({
            "status": "MISSING_ACTION"
        })

    timing_type = (
        str(timing_type)
        .lower()
        .strip()
    )

    now = datetime.now(
        timezone.utc
    )

    requested_timing = {
        "type": timing_type
    }

    # ---------------------------------
    # Resolver momento exacto
    # ---------------------------------

    if timing_type == "delay":

        try:
            delay_minutes = float(
                delay_minutes
            )

            if delay_minutes < 0:
                raise ValueError

        except (
            TypeError,
            ValueError
        ):
            return json.dumps({
                "status": "INVALID_DELAY"
            })

        requested_timing[
            "minutes"
        ] = delay_minutes

        execute_dt = (
            now +
            timedelta(
                minutes=delay_minutes
            )
        )

    elif timing_type == "absolute":

        if not execute_at:
            return json.dumps({
                "status":
                    "MISSING_EXECUTE_AT"
            })

        raw_execute_at = (
            str(execute_at)
            .strip()
        )

        try:
            execute_dt = (
                datetime.fromisoformat(
                    raw_execute_at.replace(
                        "Z",
                        "+00:00"
                    )
                )
            )

        except ValueError:
            return json.dumps({
                "status":
                    "INVALID_EXECUTE_AT"
            })

        if execute_dt.tzinfo is None:
            return json.dumps({
                "status":
                    "TIMEZONE_REQUIRED",
                "message": (
                    "execute_at debe incluir "
                    "zona horaria."
                )
            }, ensure_ascii=False)

        execute_dt = (
            execute_dt.astimezone(
                timezone.utc
            )
        )

        if execute_dt <= now:
            return json.dumps({
                "status":
                    "EXECUTE_AT_IN_PAST"
            })

        requested_timing[
            "execute_at"
        ] = raw_execute_at

    else:

        return json.dumps({
            "status":
                "INVALID_TIMING_TYPE",
            "supported": [
                "delay",
                "absolute"
            ]
        })

    # Momento único y normalizado.
    resolved_execute_at = (
        execute_dt.isoformat()
    )

    schedule_id = str(
        uuid.uuid4()
    )

    parameters = (
        parametros or {}
    )

    # ---------------------------------
    # Registro persistente Firestore
    # ---------------------------------

    schedule_ref = (
        db.collection("usuarios")
        .document(str(chat_id))
        .collection(
            "acciones_programadas"
        )
        .document(schedule_id)
    )

    schedule_data = {
        "schedule_id":
            schedule_id,

        "entity_id":
            entity_id,

        "action":
            accion,

        "parameters":
            parameters,

        "requested_timing":
            requested_timing,

        "execute_at":
            resolved_execute_at,

        "created_at":
            now.isoformat(),

        "status":
            "pending",

        "source":
            "mcp_scheduler"
    }

    try:
        schedule_ref.set(
            schedule_data
        )

    except Exception as e:
        return json.dumps({
            "status":
                "PERSISTENCE_ERROR",
            "message":
                str(e)
        }, ensure_ascii=False)

    # ---------------------------------
    # Enviar trabajo a n8n
    # ---------------------------------

    # Aunque el usuario haya pedido
    # "en N minutos", enviamos a n8n
    # un instante absoluto ya resuelto.
    # Así Firestore y n8n usan exactamente
    # el mismo momento de ejecución.
    scheduler_timing = {
        "type": "absolute",
        "execute_at":
            resolved_execute_at
    }

    payload = {
        "schedule_id":
            schedule_id,

        "chat_id":
            str(chat_id),

        "action": {
            "entity_id":
                entity_id,

            "action":
                accion,

            "parameters":
                parameters
        },

        "timing":
            scheduler_timing
    }

    try:
        response = requests.post(
            SCHEDULE_ACTION_URL,
            json=payload,
            timeout=5
        )

        if response.status_code not in (
            200,
            201
        ):
            schedule_ref.set({
                "status":
                    "failed",

                "error":
                    "SCHEDULER_ERROR",

                "http_status":
                    response.status_code
            }, merge=True)

            return json.dumps({
                "status":
                    "SCHEDULER_ERROR",

                "schedule_id":
                    schedule_id,

                "http_status":
                    response.status_code,

                "details":
                    response.text[:500]
            }, ensure_ascii=False)

        schedule_ref.set({
            "status":
                "scheduled",

            "scheduled_at":
                datetime.now(
                    timezone.utc
                ).isoformat()
        }, merge=True)

        return json.dumps({
            "status":
                "SCHEDULED",

            "schedule_id":
                schedule_id,

            "entity_id":
                entity_id,

            "action":
                accion,

            "parameters":
                parameters,

            "execute_at":
                resolved_execute_at,

            "requested_timing":
                requested_timing
        }, ensure_ascii=False, indent=2)

    except requests.exceptions.Timeout:

        schedule_ref.set({
            "status":
                "scheduler_unknown",

            "error":
                "SCHEDULER_TIMEOUT"
        }, merge=True)

        return json.dumps({
            "status":
                "SCHEDULER_TIMEOUT",

            "schedule_id":
                schedule_id
        })

    except requests.exceptions.ConnectionError:

        schedule_ref.set({
            "status":
                "failed",

            "error":
                "SCHEDULER_UNREACHABLE"
        }, merge=True)

        return json.dumps({
            "status":
                "SCHEDULER_UNREACHABLE",

            "schedule_id":
                schedule_id
        })

    except Exception as e:

        schedule_ref.set({
            "status":
                "failed",

            "error":
                str(e)
        }, merge=True)

        return json.dumps({
            "status":
                "ERROR",

            "schedule_id":
                schedule_id,

            "message":
                str(e)
        }, ensure_ascii=False)

@mcp.tool(
    description=(
        "Obtiene en tiempo real una observación del hogar "
        "por capacidad semántica, por ejemplo co2, temperature, "
        "humidity, illuminance, power u occupancy. "
        "No controla dispositivos."
    )
)
def obtener_observacion_capacidad(
    chat_id: str,
    capability: str
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not capability:
        return json.dumps({
            "status": "MISSING_CAPABILITY"
        })

    try:
        raw = (
            obtener_contexto_normalizado_hogar(
                chat_id
            )
        )

        data = json.loads(raw)

        if data.get("status") != "SUCCESS":
            return json.dumps(
                data,
                ensure_ascii=False
            )

        capability = (
            str(capability)
            .lower()
            .strip()
        )

        observations = []

        for area in data.get(
            "areas",
            []
        ):
            for obs in area.get(
                "observations",
                []
            ):
                if (
                    obs.get("capability")
                    == capability
                ):
                    observations.append({
                        "area_id":
                            area.get("area_id"),

                        "area_name":
                            area.get("area_name"),

                        "entity_id":
                            obs.get("entity_id"),

                        "entity_name":
                            obs.get("entity_name"),

                        "value":
                            obs.get("value"),

                        "unit":
                            obs.get("unit"),

                        "available":
                            obs.get("available")
                    })

        for obs in data.get(
            "unassigned",
            []
        ):
            if (
                obs.get("capability")
                == capability
            ):
                observations.append({
                    "area_id": None,
                    "area_name": None,

                    "entity_id":
                        obs.get("entity_id"),

                    "entity_name":
                        obs.get("entity_name"),

                    "value":
                        obs.get("value"),

                    "unit":
                        obs.get("unit"),

                    "available":
                        obs.get("available")
                })

        if not observations:
            return json.dumps({
                "status":
                    "OBSERVATION_NOT_FOUND",

                "capability":
                    capability
            }, ensure_ascii=False)

        return json.dumps({
            "status":
                "SUCCESS",

            "capability":
                capability,

            "timestamp":
                datetime.now().isoformat(),

            "count":
                len(observations),

            "observations":
                observations
        }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)
@mcp.tool(
    name="programar_tarea_futura",
    description=(
        "Programa una tarea que se ejecutará automáticamente en el futuro. "
        "Usa task_type='observation' para consultar más adelante una "
        "capacidad del hogar como co2, temperature, humidity, power, "
        "illuminance u occupancy. "
        "Esta herramienta SÍ crea una ejecución futura real. "
        "No sirve para calcular el horario eléctrico más barato."
    )
)
def programar_tarea_futura(
    chat_id: str,
    task_type: str,
    payload: dict,
    timing_type: str,
    delay_minutes: float | None = None,
    execute_at: str | None = None
) -> str:

    if not SCHEDULE_ACTION_URL:
        return json.dumps({
            "status": "CONFIG_ERROR",
            "message": "Falta SCHEDULE_ACTION_URL."
        }, ensure_ascii=False)

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    task_type = str(
        task_type
    ).lower().strip()

    supported_task_types = {
        "observation",
        "contextual_reasoning",
    }

    if task_type not in supported_task_types:
        return json.dumps({
            "status": "INVALID_TASK_TYPE",
            "supported": sorted(
                supported_task_types
            )
        })

    if not isinstance(payload, dict):
        return json.dumps({
            "status": "INVALID_PAYLOAD"
        })

    if task_type == "observation":

        capability = payload.get(
            "capability"
        )

        if not capability:
            return json.dumps({
                "status": "MISSING_CAPABILITY"
            })

    timing_type = str(
        timing_type
    ).lower().strip()

    now = datetime.now(
        timezone.utc
    )

    requested_timing = {
        "type": timing_type
    }

    if timing_type == "delay":

        try:
            delay_minutes = float(
                delay_minutes
            )

            if delay_minutes < 0:
                raise ValueError

        except (
            TypeError,
            ValueError
        ):
            return json.dumps({
                "status": "INVALID_DELAY"
            })

        requested_timing[
            "minutes"
        ] = delay_minutes

        execute_dt = (
            now +
            timedelta(
                minutes=delay_minutes
            )
        )

    elif timing_type == "absolute":

        if not execute_at:
            return json.dumps({
                "status":
                    "MISSING_EXECUTE_AT"
            })

        raw_execute_at = str(
            execute_at
        ).strip()

        try:
            execute_dt = (
                datetime.fromisoformat(
                    raw_execute_at.replace(
                        "Z",
                        "+00:00"
                    )
                )
            )

        except ValueError:
            return json.dumps({
                "status":
                    "INVALID_EXECUTE_AT"
            })

        if execute_dt.tzinfo is None:
            return json.dumps({
                "status":
                    "TIMEZONE_REQUIRED",
                "message":
                    "execute_at debe incluir zona horaria."
            }, ensure_ascii=False)

        execute_dt = (
            execute_dt.astimezone(
                timezone.utc
            )
        )

        if execute_dt <= now:
            return json.dumps({
                "status":
                    "EXECUTE_AT_IN_PAST"
            })

        requested_timing[
            "execute_at"
        ] = raw_execute_at

    else:
        return json.dumps({
            "status":
                "INVALID_TIMING_TYPE",
            "supported": [
                "delay",
                "absolute"
            ]
        })

    schedule_id = str(
        uuid.uuid4()
    )

    resolved_execute_at = (
        execute_dt.isoformat()
    )

    schedule_ref = (
        db.collection("usuarios")
        .document(str(chat_id))
        .collection(
            "acciones_programadas"
        )
        .document(schedule_id)
    )

    schedule_data = {
        "schedule_id":
            schedule_id,

        "task_type":
            task_type,

        "payload":
            payload,

        "requested_timing":
            requested_timing,

        "execute_at":
            resolved_execute_at,

        "created_at":
            now.isoformat(),

        "status":
            "pending",

        "source":
            "mcp_scheduler"
    }

    try:
        schedule_ref.set(
            schedule_data
        )

    except Exception as e:
        return json.dumps({
            "status":
                "PERSISTENCE_ERROR",
            "message":
                str(e)
        }, ensure_ascii=False)

    request_payload = {
        "schedule_id":
            schedule_id,

        "chat_id":
            str(chat_id),

        "task_type":
            task_type,

        "payload":
            payload,

        "timing": {
            "type": "absolute",
            "execute_at":
                resolved_execute_at
        }
    }

    try:
        response = requests.post(
            SCHEDULE_ACTION_URL,
            json=request_payload,
            timeout=5
        )

        if response.status_code not in (
            200,
            201
        ):
            schedule_ref.set({
                "status": "failed",
                "error":
                    "SCHEDULER_ERROR",
                "http_status":
                    response.status_code
            }, merge=True)

            return json.dumps({
                "status":
                    "SCHEDULER_ERROR",
                "schedule_id":
                    schedule_id,
                "http_status":
                    response.status_code,
                "details":
                    response.text[:500]
            }, ensure_ascii=False)

        schedule_ref.set({
            "status": "scheduled",
            "scheduled_at":
                datetime.now(
                    timezone.utc
                ).isoformat()
        }, merge=True)

        return json.dumps({
            "status":
                "SCHEDULED",

            "schedule_id":
                schedule_id,

            "task_type":
                task_type,

            "payload":
                payload,

            "execute_at":
                resolved_execute_at,

            "requested_timing":
                requested_timing
        }, ensure_ascii=False, indent=2)

    except requests.exceptions.Timeout:

        schedule_ref.set({
            "status":
                "scheduler_unknown",
            "error":
                "SCHEDULER_TIMEOUT"
        }, merge=True)

        return json.dumps({
            "status":
                "SCHEDULER_TIMEOUT",
            "schedule_id":
                schedule_id
        })

    except requests.exceptions.ConnectionError:

        schedule_ref.set({
            "status": "failed",
            "error":
                "SCHEDULER_UNREACHABLE"
        }, merge=True)

        return json.dumps({
            "status":
                "SCHEDULER_UNREACHABLE",
            "schedule_id":
                schedule_id
        })

    except Exception as e:

        schedule_ref.set({
            "status": "failed",
            "error": str(e)
        }, merge=True)

        return json.dumps({
            "status": "ERROR",
            "schedule_id":
                schedule_id,
            "message": str(e)
        }, ensure_ascii=False)

@mcp.tool(
    name="actualizar_estado_tarea_programada",
    description=(
        "Actualiza el estado persistente de una tarea programada. "
        "Uso interno del scheduler."
    )
)
def actualizar_estado_tarea_programada(
    chat_id: str,
    schedule_id: str,
    status: str,
    result: dict | None = None,
    error: str | None = None
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not schedule_id:
        return json.dumps({
            "status": "MISSING_SCHEDULE_ID"
        })

    allowed_statuses = {
        "scheduled",
        "executing",
        "completed",
        "cancelled",
        "failed",
    }

    status = str(status).lower().strip()

    if status not in allowed_statuses:
        return json.dumps({
            "status": "INVALID_STATUS",
            "allowed": sorted(
                allowed_statuses
            )
        })

    try:
        ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection(
                "acciones_programadas"
            )
            .document(schedule_id)
        )

        doc = ref.get()

        if not doc.exists:
            return json.dumps({
                "status":
                    "SCHEDULE_NOT_FOUND"
            })

        update = {
            "status": status,
            "updated_at":
                datetime.now(
                    timezone.utc
                ).isoformat()
        }

        if result is not None:
            update["result"] = result

        if error is not None:
            update["error"] = error

        if status == "completed":
            update["completed_at"] = (
                datetime.now(
                    timezone.utc
                ).isoformat()
            )

        ref.set(
            update,
            merge=True
        )

        return json.dumps({
            "status": "SUCCESS",
            "schedule_id":
                schedule_id,
            "task_status":
                status
        }, ensure_ascii=False)

    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)

@mcp.tool(
    name="obtener_tarea_programada",
    description=(
        "Obtiene una tarea programada persistente mediante su schedule_id. "
        "Permite comprobar su estado antes de ejecutarla."
    )
)
def obtener_tarea_programada(
    chat_id: str,
    schedule_id: str
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not schedule_id:
        return json.dumps({
            "status": "MISSING_SCHEDULE_ID"
        })

    try:
        ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("acciones_programadas")
            .document(schedule_id)
        )

        doc = ref.get()

        if not doc.exists:
            return json.dumps({
                "status": "SCHEDULE_NOT_FOUND"
            })

        data = doc.to_dict()

        return json.dumps({
            "status": "SUCCESS",
            "task": data
        }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)

@mcp.tool(
    name="cancelar_tarea_programada",
    description=(
        "Cancela una tarea futura existente mediante su schedule_id. "
        "La tarea permanecerá registrada pero no deberá ejecutarse "
        "cuando llegue su hora."
    )
)
def cancelar_tarea_programada(
    chat_id: str,
    schedule_id: str
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not schedule_id:
        return json.dumps({
            "status": "MISSING_SCHEDULE_ID"
        })

    try:
        ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("acciones_programadas")
            .document(schedule_id)
        )

        doc = ref.get()

        if not doc.exists:
            return json.dumps({
                "status": "SCHEDULE_NOT_FOUND"
            })

        data = doc.to_dict()

        current_status = data.get(
            "status"
        )

        if current_status == "cancelled":
            return json.dumps({
                "status": "ALREADY_CANCELLED",
                "schedule_id": schedule_id
            })

        if current_status == "completed":
            return json.dumps({
                "status": "ALREADY_COMPLETED",
                "schedule_id": schedule_id
            })

        ref.set({
            "status": "cancelled",
            "cancelled_at":
                datetime.now(
                    timezone.utc
                ).isoformat(),
            "updated_at":
                datetime.now(
                    timezone.utc
                ).isoformat()
        }, merge=True)

        return json.dumps({
            "status": "SUCCESS",
            "schedule_id": schedule_id,
            "task_status": "cancelled"
        }, ensure_ascii=False)

    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)

@mcp.tool(
    name="listar_tareas_programadas",
    description=(
        "Lista las tareas futuras persistentes del usuario. "
        "Úsala para localizar una programación antes de cancelarla "
        "o modificarla."
    )
)
def listar_tareas_programadas(
    chat_id: str,
    solo_pendientes: bool = True
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    try:
        ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("acciones_programadas")
        )

        tasks = []

        for doc in ref.stream():

            data = doc.to_dict()

            status = data.get(
                "status"
            )

            if (
                solo_pendientes
                and status not in {
                    "pending",
                    "scheduled",
                    "scheduler_unknown",
                }
            ):
                continue

            task_type = data.get(
                "task_type"
            )

            if not task_type:
                if data.get("entity_id"):
                    task_type = "ha_action"

            tasks.append({
                "schedule_id":
                    data.get(
                        "schedule_id",
                        doc.id
                    ),

                "task_type":
                    task_type,

                "status":
                    status,

                "execute_at":
                    data.get(
                        "execute_at"
                    ),

                "payload":
                    data.get(
                        "payload"
                    ),

                "entity_id":
                    data.get(
                        "entity_id"
                    ),

                "action":
                    data.get(
                        "action"
                    ),

                "parameters":
                    data.get(
                        "parameters"
                    ),
            })

        tasks.sort(
            key=lambda item:
                item.get("execute_at")
                or ""
        )

        return json.dumps({
            "status": "SUCCESS",
            "count": len(tasks),
            "tasks": tasks
        }, ensure_ascii=False, indent=2)

    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "message": str(e)
        }, ensure_ascii=False)

@mcp.tool(
    name="reclamar_tarea_programada",
    description=(
        "Uso interno del scheduler. Comprueba de forma atómica "
        "si una tarea programada todavía puede ejecutarse. "
        "Si está scheduled, pending o scheduler_unknown, la cambia "
        "a executing y autoriza la ejecución. "
        "Si está cancelled, completed, failed o executing, bloquea "
        "la ejecución."
    )
)
def reclamar_tarea_programada(
    chat_id: str,
    schedule_id: str
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not schedule_id:
        return json.dumps({
            "status": "MISSING_SCHEDULE_ID"
        })

    try:
        ref = (
            db.collection("usuarios")
            .document(str(chat_id))
            .collection("acciones_programadas")
            .document(schedule_id)
        )

        transaction = db.transaction()

        @firestore.transactional
        def claim(transaction, ref):

            snapshot = ref.get(
                transaction=transaction
            )

            if not snapshot.exists:
                return {
                    "status": "SCHEDULE_NOT_FOUND",
                    "allowed": False
                }

            data = snapshot.to_dict()

            current_status = data.get(
                "status"
            )

            executable_statuses = {
                "pending",
                "scheduled",
                "scheduler_unknown",
            }

            if (
                current_status
                not in executable_statuses
            ):
                return {
                    "status":
                        "EXECUTION_BLOCKED",

                    "allowed":
                        False,

                    "task_status":
                        current_status
                }

            now = datetime.now(
                timezone.utc
            ).isoformat()

            transaction.update(
                ref,
                {
                    "status":
                        "executing",

                    "execution_started_at":
                        now,

                    "updated_at":
                        now
                }
            )

            return {
                "status":
                    "EXECUTION_ALLOWED",

                "allowed":
                    True,

                "task_status":
                    "executing"
            }

        result = claim(
            transaction,
            ref
        )

        result["schedule_id"] = (
            schedule_id
        )

        return json.dumps(
            result,
            ensure_ascii=False,
            indent=2
        )

    except Exception as e:
        return json.dumps({
            "status": "ERROR",
            "allowed": False,
            "message": str(e)
        }, ensure_ascii=False)
if __name__ == "__main__":

    monitor_thread = threading.Thread(
        target=_measurement_monitor_loop,
        daemon=True
    )

    monitor_thread.start()

    print(
        "Iniciando servidor MCP energético "
        "en http://0.0.0.0:8000/sse"
    )

    mcp.run(
        transport="sse",
        host="0.0.0.0",
        port=8000
    )