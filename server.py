from fastmcp import FastMCP
import json
import requests
from datetime import datetime
from starlette.requests import Request
from starlette.responses import JSONResponse
import threading
import asyncio
from services import measurements
from app_config import db
from services.home_assistant import (_buscar_entidad_registrada, _descubrir_dispositivo_desde_entity_id, _obtener_credenciales_ha, _obtener_info_entidad_ha)
from services import electricity
from services import context as context_service
from services import scheduler
from services import household
from services import billing
from engine import main as engine_main

mcp = FastMCP("GestorEnergeticoV2")

@mcp.tool(description=("Registra o actualiza la conexión de Home Assistant de un usuario. Guarda exclusivamente ha_url y ha_token. No debe utilizarse para registrar dispositivos."))
def registrar_conexion_ha(chat_id: str, ha_url: str, ha_token: str, tipo_tarifa: str = "PVPC") -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not ha_url or not ha_token:
        return json.dumps(
            {
                "status": "MISSING_HA_CREDENTIALS",
                "message": "Se requieren URL y token de Home Assistant.",
            },
            ensure_ascii=False,
        )
    try:
        user_ref = db.collection("usuarios").document(str(chat_id))
        nuevo_usuario = not user_ref.get().exists
        data = {
            "ha_url": ha_url.rstrip("/"),
            "ha_token": ha_token,
            "electricity_config": {"contract_type": tipo_tarifa.upper()},
            "ultima_actualizacion": datetime.now().isoformat(),
        }
        if nuevo_usuario:
            data["fecha_registro"] = datetime.now().isoformat()
        user_ref.set(data, merge=True)
        return json.dumps(
            {"status": "SUCCESS", "message": "Conexión con Home Assistant guardada correctamente."},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

def _obtener_dispositivos_ha(chat_id: str) -> dict:
    """
    Función interna.
    Consulta Firestore + Home Assistant y devuelve un resultado estructurado.
    """
    if not chat_id:
        return {"status": "MISSING_CHAT_ID", "message": "No se recibió chat_id.", "inline_keyboard": []}

    user_doc = db.collection("usuarios").document(str(chat_id)).get()
    if not user_doc.exists:
        return {"status": "USER_NOT_FOUND", "message": "El usuario no está registrado.", "inline_keyboard": []}

    user_data = user_doc.to_dict()
    ha_url = user_data.get("ha_url")
    ha_token = user_data.get("ha_token")
    if not ha_url or not ha_token:
        return {
            "status": "HA_CREDENTIALS_MISSING",
            "message": "El usuario no tiene configurada la URL o el token de Home Assistant.",
            "inline_keyboard": [],
        }

    ha_url = ha_url.rstrip("/")
    headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}

    try:
        res = requests.get(f"{ha_url}/api/states", headers=headers, timeout=5)
    except requests.exceptions.Timeout:
        return {"status": "HA_TIMEOUT", "message": "Home Assistant no respondió dentro del tiempo esperado.", "inline_keyboard": []}
    except requests.exceptions.ConnectionError:
        return {"status": "HA_UNREACHABLE", "message": "No se pudo establecer conexión con Home Assistant.", "inline_keyboard": []}
    except requests.exceptions.RequestException as e:
        return {
            "status": "HA_REQUEST_ERROR",
            "message": f"Error realizando la petición a Home Assistant: {str(e)}",
            "inline_keyboard": [],
        }

    if res.status_code in (401, 403):
        return {
            "status": "HA_AUTH_ERROR",
            "message": "Home Assistant rechazó el token de acceso.",
            "http_status": res.status_code,
            "inline_keyboard": [],
        }
    if res.status_code != 200:
        return {
            "status": "HA_HTTP_ERROR",
            "message": f"Home Assistant respondió con HTTP {res.status_code}.",
            "http_status": res.status_code,
            "inline_keyboard": [],
        }

    try:
        states = res.json()
    except Exception:
        return {
            "status": "INVALID_HA_RESPONSE",
            "message": "Home Assistant respondió, pero la respuesta no era JSON válido.",
            "inline_keyboard": [],
        }

    dominios_validos = (
        "switch.", "light.", "climate.", "cover.", "fan.", "lock.", "media_player.", "sensor.", "binary_sensor.",
    )
    palabras_ignorar = [
        "_led", "_apagado_automatico", "_actualizacion_automatica", "apagar en", "protección de energía", "sobrecargado",
    ]
    keyboard = []
    entidades_encontradas = []

    for item in states:
        entity_id = item.get("entity_id", "")
        attrs = item.get("attributes", {})
        if not entity_id.startswith(dominios_validos):
            continue
        if attrs.get("entity_category") in ["diagnostic", "config"]:
            continue
        if any(palabra in entity_id.lower() for palabra in palabras_ignorar):
            continue

        nombre = attrs.get("friendly_name", entity_id)
        entidades_encontradas.append({
            "entity_id": entity_id,
            "nombre": nombre,
            "domain": entity_id.split(".")[0],
            "device_class": attrs.get("device_class"),
            "state": item.get("state"),
            "unit": attrs.get("unit_of_measurement"),
        })

        callback_data = f"reg:{entity_id}"
        if len(callback_data.encode("utf-8")) <= 64:
            keyboard.append([{"text": nombre, "callback_data": callback_data}])

    if not entidades_encontradas:
        return {
            "status": "NO_ELIGIBLE_DEVICES",
            "message": "Home Assistant respondió correctamente, pero no se encontraron entidades compatibles.",
            "total_entities_ha": len(states),
            "device_count": 0,
            "inline_keyboard": [],
        }

    return {
        "status": "SUCCESS",
        "message": "Dispositivos obtenidos correctamente desde Home Assistant.",
        "total_entities_ha": len(states),
        "device_count": len(entidades_encontradas),
        "entities": entidades_encontradas,
        "inline_keyboard": keyboard,
    }

@mcp.tool(description=("Descubre los dispositivos y sensores disponibles en el Home Assistant del usuario. Devuelve también el estado de la conexión y errores explícitos."))
def obtener_botones_dispositivos(chat_id: str) -> str:
    try:
        resultado = _obtener_dispositivos_ha(str(chat_id))
        return json.dumps(resultado, ensure_ascii=False, indent=2)
    except Exception as e:
        return json.dumps(
            {"status": "INTERNAL_ERROR", "message": str(e), "inline_keyboard": []},
            ensure_ascii=False,
        )

@mcp.custom_route("/api/botones-dispositivos", methods=["POST", "GET"])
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
        return JSONResponse({"inline_keyboard": []}, status_code=400)

    resultado = _obtener_dispositivos_ha(str(chat_id))
    return JSONResponse({"inline_keyboard": resultado.get("inline_keyboard", [])})

@mcp.custom_route("/api/delete-user", methods=["POST"])
async def delete_user(request: Request):
    try:
        data = await request.json()
        chat_id = str(data.get("chat_id", "")).strip()
        if chat_id.startswith("="):
            chat_id = chat_id[1:]

        print(f"--> TARGETING FIRESTORE DOCUMENT ID: '{chat_id}'")

        if not chat_id:
            return JSONResponse({"success": False, "error": "Missing chat_id"}, status_code=400)

        user_ref = db.collection("usuarios").document(chat_id)
        db.recursive_delete(user_ref)
        print(f"Successfully purged Firestore document and all subcollections: {chat_id}")
        return JSONResponse({"status": "success", "deleted_chat_id": chat_id})
    except Exception as e:
        print(f"Error purging account: {e}")
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

@mcp.custom_route("/api/save-bill", methods=["POST"])
async def api_save_bill(request: Request):
    try:
        data = await request.json()
        chat_id = str(data.get("chat_id", "")).strip()
        document_id = data.get("document_id")
        if not chat_id:
            return JSONResponse({"status": "MISSING_CHAT_ID"}, status_code=400)

        campos = {k: v for k, v in data.items() if k not in ("chat_id", "document_id")}
        resultado = billing.guardar_factura(chat_id, document_id, **campos)
        return JSONResponse(resultado)
    except Exception as e:
        return JSONResponse({"status": "ERROR", "message": str(e)}, status_code=500)

@mcp.custom_route("/api/bill-context", methods=["POST"])
async def api_bill_context(request: Request):
    try:
        data = await request.json()
        chat_id = str(data.get("chat_id", "")).strip()
        exclude_document_id = data.get("exclude_document_id")
        if not chat_id:
            return JSONResponse({"status": "MISSING_CHAT_ID"}, status_code=400)

        resultado = billing.obtener_contexto_factura(chat_id, exclude_document_id=exclude_document_id)
        return JSONResponse(resultado)
    except Exception as e:
        return JSONResponse({"status": "ERROR", "message": str(e)}, status_code=500)

@mcp.tool(name="consultar_precio_luz")
def consultar_precio_luz(chat_id: str) -> str:
    return electricity.consultar_precio_luz(chat_id)

@mcp.tool(name="actualizar_config_tarifa")
def actualizar_config_tarifa(chat_id: str, contract_type: str, fixed_rate: float | None = None) -> str:
    return electricity.actualizar_config_tarifa(chat_id, contract_type, fixed_rate)

@mcp.tool(name="calcular_mejor_horario_electrico", description=("Calcula qué horario sería más económico para usar un electrodoméstico según los precios de electricidad. NO programa una ejecución futura, NO crea tareas y NO sirve para consultar sensores más adelante."))
def planificar_tarea(chat_id: str, dispositivo: str, duracion_horas: int = 1) -> str:
    return electricity.planificar_tarea(chat_id=chat_id, dispositivo=dispositivo, duracion_horas=duracion_horas)

@mcp.tool(description=("Consulta en tiempo real un dispositivo físico registrado por el usuario. Obtiene desde Home Assistant los estados actuales de todas las entidades ,asociadas al dispositivo: sensores, interruptores, clima, consumo, temperatura, humedad y cualquier otra capacidad disponible."))
def obtener_estado_dispositivo_ha(chat_id: str, dispositivo: str = "") -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})

    try:
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({"status": error})

        headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}
        devices_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos_v2")
        device_docs = list(devices_ref.stream())

        if not device_docs:
            return json.dumps(
                {"status": "NO_REGISTERED_DEVICES", "message": "El usuario no tiene dispositivos registrados."},
                ensure_ascii=False,
            )

        busqueda = dispositivo.lower().strip()
        dispositivos_seleccionados = []
        for device_doc in device_docs:
            device_data = device_doc.to_dict()
            nombre_device = device_data.get("nombre") or device_data.get("modelo") or device_doc.id
            entity_docs = list(device_doc.reference.collection("entidades").stream())
            entidades = [entity_doc.to_dict() for entity_doc in entity_docs]

            if busqueda:
                coincide = busqueda in nombre_device.lower()
                if not coincide:
                    for entity in entidades:
                        entity_id = entity.get("entity_id", "")
                        nombre_entidad = entity.get("nombre", "")
                        if busqueda in entity_id.lower() or busqueda in nombre_entidad.lower():
                            coincide = True
                            break
                if not coincide:
                    continue

            dispositivos_seleccionados.append({
                "device_id": device_doc.id,
                "nombre": nombre_device,
                "fabricante": device_data.get("fabricante"),
                "modelo": device_data.get("modelo"),
                "entities": entidades,
            })

        if not dispositivos_seleccionados:
            return json.dumps(
                {
                    "status": "DEVICE_NOT_FOUND",
                    "message": f"No se encontró un dispositivo registrado que coincida con '{dispositivo}'.",
                },
                ensure_ascii=False,
            )

        response = requests.get(f"{ha_url}/api/states", headers=headers, timeout=5)
        if response.status_code in (401, 403):
            return json.dumps({"status": "HA_AUTH_ERROR"})
        if response.status_code != 200:
            return json.dumps({"status": "HA_HTTP_ERROR", "http_status": response.status_code})

        states = response.json()
        states_by_id = {state.get("entity_id"): state for state in states}
        resultado = []

        for device in dispositivos_seleccionados:
            entidades_live = []
            for stored_entity in device["entities"]:
                entity_id = stored_entity.get("entity_id")
                if not entity_id:
                    continue

                live = states_by_id.get(entity_id)
                if not live:
                    entidades_live.append({"entity_id": entity_id, "available": False})
                    continue

                attrs = live.get("attributes", {})
                entidades_live.append({
                    "entity_id": entity_id,
                    "nombre": attrs.get("friendly_name", stored_entity.get("nombre", entity_id)),
                    "domain": entity_id.split(".", 1)[0],
                    "device_class": attrs.get("device_class") or stored_entity.get("device_class"),
                    "state_class": attrs.get("state_class") or stored_entity.get("state_class"),
                    "state": live.get("state"),
                    "unit": attrs.get("unit_of_measurement"),
                    "last_changed": live.get("last_changed"),
                    "last_updated": live.get("last_updated"),
                    "available": live.get("state") != "unavailable",
                })

            resultado.append({
                "device_id": device["device_id"],
                "nombre": device["nombre"],
                "fabricante": device["fabricante"],
                "modelo": device["modelo"],
                "entities": entidades_live,
            })

        return json.dumps(
            {"status": "SUCCESS", "device_count": len(resultado), "devices": resultado},
            ensure_ascii=False,
            indent=2,
        )

    except requests.exceptions.ConnectionError:
        return json.dumps({"status": "HA_UNREACHABLE"})
    except requests.exceptions.Timeout:
        return json.dumps({"status": "HA_TIMEOUT"})
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

@mcp.tool(description=("Controla en tiempo real una entidad de Home Assistant perteneciente a un dispositivo registrado por el usuario. Permite encender o apagar entidades compatibles y verifica los permisos mediante dispositivos_v2."))
def controlar_dispositivo_real_ha(chat_id: str, entity_id: str, accion: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID", "message": "Se requiere chat_id."}, ensure_ascii=False)
    if not entity_id:
        return json.dumps({"status": "MISSING_ENTITY_ID", "message": "Se requiere entity_id."}, ensure_ascii=False)

    try:
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({"status": error}, ensure_ascii=False)
        headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}
        registro = _buscar_entidad_registrada(chat_id=chat_id, entity_id=entity_id)

        if not registro:
            return json.dumps(
                {
                    "status": "DEVICE_NOT_REGISTERED",
                    "message": f"La entidad '{entity_id}' no pertenece a ningún dispositivo registrado por este usuario.",
                },
                ensure_ascii=False,
            )

        accion_clean = accion.lower().strip()
        if accion_clean in ["apagar", "turn_off", "off"]:
            service = "turn_off"
        elif accion_clean in ["encender", "turn_on", "on"]:
            service = "turn_on"
        else:
            return json.dumps(
                {"status": "INVALID_ACTION", "message": f"La acción '{accion}' no está soportada. Utiliza encender o apagar."},
                ensure_ascii=False,
            )

        if "." not in entity_id:
            return json.dumps(
                {"status": "INVALID_ENTITY_ID", "message": f"entity_id no válido: {entity_id}"},
                ensure_ascii=False,
            )

        domain = entity_id.split(".", 1)[0]
        service_url = f"{ha_url}/api/services/{domain}/{service}"
        response = requests.post(service_url, headers=headers, json={"entity_id": entity_id}, timeout=5)

        if response.status_code in (401, 403):
            return json.dumps(
                {"status": "HA_AUTH_ERROR", "message": "Home Assistant rechazó las credenciales."},
                ensure_ascii=False,
            )
        if response.status_code != 200:
            return json.dumps(
                {
                    "status": "HA_CONTROL_ERROR",
                    "http_status": response.status_code,
                    "message": "Home Assistant no pudo ejecutar la acción solicitada.",
                    "details": response.text[:500],
                },
                ensure_ascii=False,
            )

        estado_actualizado = _obtener_info_entidad_ha(ha_url=ha_url, ha_token=ha_token, entity_id=entity_id)
        if estado_actualizado:
            device_id = registro["device_id"]
            entity_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos_v2").document(device_id).collection("entidades").document(entity_id)
            entity_ref.set(estado_actualizado, merge=True)
            estado_final = estado_actualizado.get("ultimo_estado")
        else:
            estado_final = None

        return json.dumps(
            {
                "status": "SUCCESS",
                "device_id": registro["device_id"],
                "entity_id": entity_id,
                "accion": service,
                "estado_actual": estado_final,
                "message": "Acción ejecutada correctamente en Home Assistant.",
            },
            ensure_ascii=False,
            indent=2,
        )

    except requests.exceptions.Timeout:
        return json.dumps(
            {"status": "HA_TIMEOUT", "message": "Home Assistant tardó demasiado en responder."},
            ensure_ascii=False,
        )
    except requests.exceptions.ConnectionError:
        return json.dumps(
            {"status": "HA_UNREACHABLE", "message": "No se pudo conectar con Home Assistant."},
            ensure_ascii=False,
        )
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

@mcp.tool(description=("Controla una entidad de Home Assistant de forma genérica y segura. La entidad debe existir en el Home Assistant del usuario. Solo permite acciones explícitamente autorizadas por dominio."))
def controlar_entidad_ha(chat_id: str, entity_id: str, accion: str, parametros: dict | None = None) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"})
    if not entity_id or "." not in entity_id:
        return json.dumps({"status": "INVALID_ENTITY_ID"})
    parametros = parametros or {}
    if not isinstance(parametros, dict):
        return json.dumps({"status": "INVALID_PARAMETERS"})
    try:
        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({"status": error}, ensure_ascii=False)
        estado_antes = _obtener_info_entidad_ha(ha_url=ha_url, ha_token=ha_token, entity_id=entity_id)
        if not estado_antes:
            return json.dumps({"status": "ENTITY_NOT_FOUND", "entity_id": entity_id}, ensure_ascii=False)

        domain = entity_id.split(".", 1)[0]
        acciones_permitidas = {
            "switch": {"turn_on", "turn_off"},
            "light": {"turn_on", "turn_off"},
            "fan": {"turn_on", "turn_off"},
            "climate": {"turn_on", "turn_off", "set_temperature", "set_hvac_mode"},
            "cover": {"open_cover", "close_cover", "stop_cover"},
            "lock": {"lock", "unlock"},
        }

        if domain not in acciones_permitidas:
            return json.dumps({"status": "DOMAIN_NOT_CONTROLLABLE", "domain": domain}, ensure_ascii=False)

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
            return json.dumps(
                {
                    "status": "ACTION_NOT_ALLOWED",
                    "domain": domain,
                    "accion": accion,
                    "allowed_actions": sorted(acciones_permitidas[domain]),
                },
                ensure_ascii=False,
            )
        payload = {"entity_id": entity_id}
        attrs = estado_antes.get("attributes", {})
        if accion == "set_temperature":
            temperature = parametros.get("temperature")
            if temperature is None:
                return json.dumps({"status": "MISSING_TEMPERATURE"})

            try:
                temperature = float(temperature)
            except (TypeError, ValueError):
                return json.dumps({"status": "INVALID_TEMPERATURE"})

            min_temp = attrs.get("min_temp")
            max_temp = attrs.get("max_temp")
            if (min_temp is not None and temperature < float(min_temp)) or (
                max_temp is not None and temperature > float(max_temp)
            ):
                return json.dumps(
                    {
                        "status": "TEMPERATURE_OUT_OF_RANGE",
                        "temperature": temperature,
                        "min_temp": min_temp,
                        "max_temp": max_temp,
                    },
                    ensure_ascii=False,
                )
            payload["temperature"] = temperature
        elif accion == "set_hvac_mode":
            hvac_mode = parametros.get("hvac_mode")
            if not hvac_mode:
                return json.dumps({"status": "MISSING_HVAC_MODE"})
            hvac_mode = str(hvac_mode).lower().strip()
            supported_modes = attrs.get("hvac_modes", [])
            if supported_modes and hvac_mode not in supported_modes:
                return json.dumps(
                    {"status": "HVAC_MODE_NOT_SUPPORTED", "hvac_mode": hvac_mode, "supported_modes": supported_modes},
                    ensure_ascii=False,
                )
            payload["hvac_mode"] = hvac_mode
        headers = {"Authorization": f"Bearer {ha_token}", "Content-Type": "application/json"}

        response = requests.post(f"{ha_url}/api/services/{domain}/{accion}", headers=headers, json=payload, timeout=5)

        if response.status_code in (401, 403):
            return json.dumps({"status": "HA_AUTH_ERROR"})
        if response.status_code != 200:
            return json.dumps(
                {"status": "HA_CONTROL_ERROR", "http_status": response.status_code, "details": response.text[:500]},
                ensure_ascii=False,
            )
        estado_despues = _obtener_info_entidad_ha(ha_url=ha_url, ha_token=ha_token, entity_id=entity_id)

        return json.dumps(
            {
                "status": "SUCCESS",
                "entity_id": entity_id,
                "domain": domain,
                "accion": accion,
                "parameters": parametros,
                "before": estado_antes,
                "after": estado_despues,
            },
            ensure_ascii=False,
            indent=2,
        )

    except requests.exceptions.Timeout:
        return json.dumps({"status": "HA_TIMEOUT"})
    except requests.exceptions.ConnectionError:
        return json.dumps({"status": "HA_UNREACHABLE"})
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

@mcp.tool(name="iniciar_medicion_consumo", description=("Inicia o verifica una sesión persistente de medición de consumo. DEBE utilizarse cada vez que el usuario pida comenzar una medición, incluso si la conversación indica que ya había una sesión anterior. La memoria conversacional NO permite saber si una medición sigue activa. Si ya existe realmente una sesión para el mismo sensor devuelve ALREADY_MEASURING; si no existe crea una nueva y devuelve MEASUREMENT_STARTED. power_entity_id debe medir potencia en W o kW. No enciende ni apaga dispositivos."))
def iniciar_medicion_consumo(
    chat_id: str,
    power_entity_id: str,
    nombre_tarea: str = "Medición de consumo",
    modo: str | None = None,
    start_threshold_w: float = 5.0,
    finish_threshold_w: float = 3.0,
    finish_persistence_minutes: float = 5.0,
) -> str:
    return measurements.iniciar_medicion_consumo(
        chat_id=chat_id,
        power_entity_id=power_entity_id,
        nombre_tarea=nombre_tarea,
        modo=modo,
        start_threshold_w=start_threshold_w,
        finish_threshold_w=finish_threshold_w,
        finish_persistence_minutes=finish_persistence_minutes,
    )

@mcp.tool(description="Elimina o desvincula un dispositivo del perfil del usuario en la base de datos.")
def desvincular_dispositivo_usuario(chat_id: str, entity_id: str) -> str:
    if not chat_id:
        return "Error: Se requiere chat_id."
    doc_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos").document(entity_id)
    if not doc_ref.get().exists:
        return f"El dispositivo '{entity_id}' no existe en tu lista."
    doc_ref.delete()
    return f"✅ El dispositivo '{entity_id}' ha sido eliminado de tu lista de dispositivos en la aplicación."

@mcp.tool(description=("Registra un dispositivo físico completo de Home Assistant. Recibe cualquier entity_id perteneciente al dispositivo, descubre automáticamente todas sus entidades y guarda su estructura y metadatos. Si la entidad no está asociada a ningún dispositivo físico en el registro de Home Assistant (por ejemplo, helpers, entidades de plantilla, o entidades simuladas creadas manualmente), la registra igualmente como un dispositivo de una sola entidad, usando la propia entidad como identificador."))
def registrar_dispositivo_completo_ha(chat_id: str, entity_id: str) -> str:
    try:
        if not chat_id:
            return json.dumps({"status": "MISSING_CHAT_ID"})

        ha_url, ha_token, error = _obtener_credenciales_ha(chat_id)
        if error:
            return json.dumps({"status": error})
        device = _descubrir_dispositivo_desde_entity_id(ha_url, ha_token, entity_id)
        device_id = device["device_id"]
        device_ref = db.collection("usuarios").document(str(chat_id)).collection("dispositivos_v2").document(device_id)

        device_ref.set(
            {
                "ha_device_id": device_id,
                "nombre": device.get("name"),
                "fabricante": device.get("manufacturer"),
                "modelo": device.get("model"),
                "sw_version": device.get("sw_version"),
                "hw_version": device.get("hw_version"),
                "area_id": device.get("area_id"),
                "area_name": device.get("area_name"),
                "ultima_sincronizacion": datetime.now().isoformat(),
                "numero_entidades": len(device.get("entities", [])),
                "es_dispositivo_virtual": device.get("is_virtual_device", False),
            },
            merge=True,
        )
        entidades_guardadas = []

        for sibling_entity_id in device.get("entities", []):
            info = _obtener_info_entidad_ha(ha_url, ha_token, sibling_entity_id)
            if not info:
                continue

            entity_ref = device_ref.collection("entidades").document(sibling_entity_id)
            entity_ref.set(info, merge=True)
            entidades_guardadas.append({
                "entity_id": sibling_entity_id,
                "domain": info.get("domain"),
                "device_class": info.get("device_class"),
                "unit": info.get("unit"),
            })

        return json.dumps(
            {
                "status": "SUCCESS",
                "device_id": device_id,
                "nombre": device.get("name"),
                "fabricante": device.get("manufacturer"),
                "modelo": device.get("model"),
                "entity_count": len(entidades_guardadas),
                "entities": entidades_guardadas,
                "area_id": device.get("area_id"),
                "area_name": device.get("area_name"),
            },
            ensure_ascii=False,
            indent=2,
        )

    except PermissionError as e:
        return json.dumps({"status": "HA_AUTH_ERROR", "message": str(e)}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"status": "ERROR", "message": str(e)}, ensure_ascii=False)

@mcp.tool(description=("Lista los dispositivos físicos ya registrados por el usuario, con su nombre, fabricante, modelo, habitación y número de entidades - pensado para que el usuario pueda repasar rápidamente qué tiene registrado sin tener que consultar Home Assistant de nuevo."))
def listar_dispositivos_registrados(chat_id: str) -> str:
    if not chat_id:
        return json.dumps({"status": "MISSING_CHAT_ID"}, ensure_ascii=False)
    docs = db.collection("usuarios").document(str(chat_id)).collection("dispositivos_v2").stream()

    dispositivos = [
        {
            "device_id": doc.id,
            "nombre": data.get("nombre"),
            "fabricante": data.get("fabricante"),
            "modelo": data.get("modelo"),
            "area_name": data.get("area_name"),
            "numero_entidades": data.get("numero_entidades"),
            "es_dispositivo_virtual": data.get("es_dispositivo_virtual", False),
        }
        for doc in docs
        for data in [doc.to_dict() or {}]
    ]

    return json.dumps({"status": "SUCCESS", "dispositivos": dispositivos}, ensure_ascii=False)

@mcp.tool(description=("Herramienta PRINCIPAL para obtener el contexto actual del hogar. Devuelve información semántica normalizada y organizada por habitaciones para uso INTERNO del razonamiento del agente. NO debes reproducir literalmente su JSON ni enumerar todas sus observaciones. A partir del resultado, genera para el usuario un resumen breve centrado únicamente en energía, confort, ocupación y situaciones destacables."))
def obtener_contexto_normalizado_hogar(chat_id: str) -> str:
    return context_service.obtener_contexto_normalizado_hogar(chat_id)

@mcp.tool(description=("Consulta los próximos eventos del calendario para aportar contexto temporal al razonamiento. La información del calendario es contexto y no debe tratarse como prueba física de ocupación."))
def consultar_contexto_calendario() -> str:
    return context_service.consultar_contexto_calendario()

@mcp.tool(description=("Propone al usuario una acción concreta sobre un dispositivo, pidiéndole confirmación explícita por Telegram (botones Sí/No) ANTES de ejecutarla. Úsala cuando detectes una oportunidad de confort o ahorro energético que valga la pena proponer, en vez de programar_accion_ha (que programa sin pedir permiso) o controlar_entidad_ha (que actúa inmediatamente sin preguntar).\n\naction_timing debe ser exactamente la cadena 'now' si la acción debe ejecutarse en cuanto el usuario confirme, o un timestamp ISO-8601 con zona horaria si conviene ejecutarla más tarde (por ejemplo, un rato antes de que empiece algo, para darle tiempo a hacer efecto, no justo en el momento en que ya es tarde para que sirva de algo). Elige el momento pensando en cuándo la acción realmente tiene que haber surtido efecto, no en el instante exacto del evento.\n\nSi el usuario confirma, la acción se ejecuta (inmediatamente o en el momento elegido, según action_timing) y se le informa del resultado. Si no confirma, no se hace nada. Esta herramienta NUNCA ejecuta nada por sí misma; solo registra la propuesta y la envía para confirmación."))
def proponer_accion_hogar(chat_id: str, entity_id: str, accion: str, action_timing: str, proposal_message: str, parametros: dict | None = None, motivo: str | None = None) -> str:
    return scheduler.proponer_accion_hogar(
        chat_id=chat_id,
        entity_id=entity_id,
        accion=accion,
        action_timing=action_timing,
        proposal_message=proposal_message,
        parametros=parametros,
        motivo=motivo,
    )

@mcp.tool(description=("Propone al usuario un PLAN de varios pasos sobre uno o más dispositivos, en un único mensaje con una única confirmación Sí/No por Telegram - a diferencia de proponer_accion_hogar, que es para un solo paso. Úsala cuando la mejor solución requiera más de una acción en momentos distintos (por ejemplo: encender algo ahora, apagarlo más tarde, y volver a encenderlo en otro momento porque el precio de la luz es más bajo entonces).\n\nsteps debe ser una lista no vacía de objetos, cada uno con:\n- step_timing: la cadena 'now', o un timestamp ISO-8601 con zona horaria.\n- entity_id, action, parameters: igual que en controlar_entidad_ha.\n\nElige el timing de cada paso pensando en cuándo debe haber surtido efecto, nunca copiando sin más la hora exacta de un evento.\n\nplan_message debe explicar TODO el plan de forma clara y transparente en español: qué se hará, cuándo y por qué, incluyendo un ahorro en euros SOLO si puede calcularse honestamente a partir de datos reales de precio y consumo ya consultados - nunca un número inventado. Si no se puede calcular un ahorro concreto, describe la diferencia de precio sin fabricar una cifra en euros.\n\nSi el usuario confirma, cada paso se ejecuta o programa según su propio step_timing. Si no confirma, no se hace nada. Esta herramienta NUNCA ejecuta nada por sí misma; solo registra la propuesta y la envía para confirmación."))
def proponer_plan_hogar(chat_id: str, plan_message: str, steps: list, motivo: str | None = None) -> str:
    return scheduler.proponer_plan_hogar(chat_id=chat_id, plan_message=plan_message, steps=steps, motivo=motivo)

@mcp.tool(description=("Programa una acción futura sobre una entidad de Home Assistant. Puede programarse después de un número de minutos o para una fecha y hora absoluta. No ejecuta la acción inmediatamente."))
def programar_accion_ha(chat_id: str, entity_id: str, accion: str, timing_type: str, parametros: dict | None = None, delay_minutes: float | None = None, execute_at: str | None = None) -> str:
    return scheduler.programar_accion_ha(
        chat_id=chat_id,
        entity_id=entity_id,
        accion=accion,
        timing_type=timing_type,
        parametros=parametros,
        delay_minutes=delay_minutes,
        execute_at=execute_at,
    )

@mcp.tool(description=("Obtiene en tiempo real una observación del hogar por capacidad semántica, por ejemplo co2, temperature, humidity, illuminance, power u occupancy. No controla dispositivos."))
def obtener_observacion_capacidad(chat_id: str, capability: str) -> str:
    return context_service.obtener_observacion_capacidad(chat_id=chat_id, capability=capability)

@mcp.tool(name="programar_tarea_futura", description=("Programa una tarea que se ejecutará automáticamente en el futuro. Esta herramienta SÍ crea una ejecución futura real. No sirve para calcular el horario eléctrico más barato.\n\nAdmite dos valores de task_type, con formas de payload DISTINTAS e INCOMPATIBLES entre sí:\n\n1) task_type='observation': para consultar más adelante UNA capacidad concreta del hogar. payload DEBE contener 'capability' (por ejemplo co2, temperature, humidity, power, illuminance u occupancy). Ejemplo: payload={\"capability\": \"co2\"}. Si falta 'capability' la herramienta devuelve MISSING_CAPABILITY y NO programa nada.\n\n2) task_type='contextual_reasoning': para reevaluar una situación completa más adelante (por ejemplo, justo antes de que empiece un evento de calendario), usando en ese momento todas las herramientas MCP que sean necesarias (contexto del hogar, precio de la luz, etc.), no solo una medición. payload NO necesita 'capability'; en su lugar debe describir el contexto relevante en campos libres, por ejemplo: payload={\"calendar_event_title\": \"...\", \"calendar_event_start\": \"...\", \"calendar_event_end\": \"...\", \"relevance\": \"por qué merece la pena reevaluar\"}.\n\nSi el resultado de esta llamada no tiene status='SCHEDULED' con un schedule_id real, la tarea NO se ha programado: no informes al usuario ni reportes internamente que algo quedó programado a menos que hayas visto ese SCHEDULED con su schedule_id."))
def programar_tarea_futura(chat_id: str, task_type: str, payload: dict, timing_type: str, delay_minutes: float | None = None, execute_at: str | None = None) -> str:
    return scheduler.programar_tarea_futura(
        chat_id=chat_id,
        task_type=task_type,
        payload=payload,
        timing_type=timing_type,
        delay_minutes=delay_minutes,
        execute_at=execute_at,
    )

@mcp.tool(name="actualizar_estado_tarea_programada", description=("Actualiza el estado persistente de una tarea programada. Uso interno del scheduler."))
def actualizar_estado_tarea_programada(chat_id: str, schedule_id: str, status: str, result: dict | None = None, error: str | None = None) -> str:
    return scheduler.actualizar_estado_tarea_programada(
        chat_id=chat_id,
        schedule_id=schedule_id,
        status=status,
        result=result,
        error=error,
    )

@mcp.tool(name="obtener_tarea_programada", description=("Obtiene una tarea programada persistente mediante su schedule_id. Permite comprobar su estado antes de ejecutarla."))
def obtener_tarea_programada(chat_id: str, schedule_id: str) -> str:
    return scheduler.obtener_tarea_programada(chat_id=chat_id, schedule_id=schedule_id)

@mcp.tool(name="cancelar_tarea_programada", description=("Cancela una tarea futura existente mediante su schedule_id. La tarea permanecerá registrada pero no deberá ejecutarse cuando llegue su hora."))
def cancelar_tarea_programada(chat_id: str, schedule_id: str) -> str:
    return scheduler.cancelar_tarea_programada(chat_id=chat_id, schedule_id=schedule_id)

@mcp.tool(name="listar_tareas_programadas", description=("Lista las tareas futuras persistentes del usuario. Úsala para localizar una programación antes de cancelarla o modificarla."))
def listar_tareas_programadas(chat_id: str, solo_pendientes: bool = True) -> str:
    return scheduler.listar_tareas_programadas(chat_id=chat_id, solo_pendientes=solo_pendientes)

@mcp.tool(name="reclamar_tarea_programada", description=("Uso interno del scheduler. Comprueba de forma atómica si una tarea programada todavía puede ejecutarse. Si está scheduled, pending o scheduler_unknown, la cambia a executing y autoriza la ejecución. Si está cancelled, completed, failed o executing, bloquea la ejecución."))
def reclamar_tarea_programada(chat_id: str, schedule_id: str) -> str:
    return scheduler.reclamar_tarea_programada(chat_id=chat_id, schedule_id=schedule_id)

@mcp.tool(description=("Obtiene la ficha personal del usuario: nombre, edad, número de ocupantes, si tiene mascotas y de qué tipo, si está actualmente en modo vacaciones y notas libres. Úsalo antes de evaluar la urgencia de una situación (por ejemplo, movimiento detectado) o antes de dar consejos que dependan del contexto del hogar. También úsalo para saber qué información ya tienes del usuario y qué te falta por preguntar."))
def obtener_perfil_hogar(chat_id: str) -> str:
    return json.dumps(household.obtener_perfil_hogar(chat_id), ensure_ascii=False)

@mcp.tool(description=("Actualiza la ficha personal del usuario. Solo modifica los campos proporcionados; el resto se mantiene sin cambios. Debe llamarse cada vez que el usuario aporte información relevante en la conversación, como su nombre, edad, el número de personas que viven en casa, si tiene mascotas, o que se va o vuelve de vacaciones. No preguntes todos los campos de golpe si no vienen al caso; pregunta solo lo que la conversación sugiera que falta, y no insistas en datos que el usuario no quiera dar (por ejemplo la edad es opcional)."))
def actualizar_perfil_hogar(
    chat_id: str,
    name: str | None = None,
    age: int | None = None,
    occupants: int | None = None,
    has_pets: bool | None = None,
    pet_types: list | None = None,
    vacation_mode: bool | None = None,
    vacation_until: str | None = None,
    pet_with_user: bool | None = None,
    notes: str | None = None,
) -> str:
    return json.dumps(
        household.actualizar_perfil_hogar(
            chat_id,
            name=name,
            age=age,
            occupants=occupants,
            has_pets=has_pets,
            pet_types=pet_types,
            vacation_mode=vacation_mode,
            vacation_until=vacation_until,
            pet_with_user=pet_with_user,
            notes=notes,
        ),
        ensure_ascii=False,
    )

def _run_proactive_engine():
    asyncio.run(engine_main.main())
if __name__ == "__main__":
    measurement_monitor_thread = threading.Thread(target=measurements.measurement_monitor_loop, daemon=True)
    proactive_engine_thread = threading.Thread(target=_run_proactive_engine, daemon=True)
    measurement_monitor_thread.start()
    proactive_engine_thread.start()

    print("Monitor de mediciones iniciado.")
    print("Motor proactivo (multi-usuario, basado en eventos) iniciado.")
    print("Iniciando servidor MCP energético en http://0.0.0.0:8000/sse")

    mcp.run(transport="sse", host="0.0.0.0", port=8000)
