from fastmcp import FastMCP
from google.cloud import firestore
import json
import os
import requests
from datetime import datetime
from starlette.requests import Request
from starlette.responses import JSONResponse
import re
from semantic import _normalizar_entidad_contexto

mcp = FastMCP("GestorEnergeticoV2")
db = firestore.Client.from_service_account_json("credenciales_google.json")
CALENDAR_CONTEXT_URL = os.getenv(
    "CALENDAR_CONTEXT_URL"
)

@mcp.tool( description=( "Registra o actualiza la conexión de Home Assistant de un usuario. Guarda exclusivamente ha_url y ha_token. No debe utilizarse para registrar dispositivos.") )
def registrar_conexion_ha(
    chat_id: str,
    ha_url: str,
    ha_token: str,
    tipo_tarifa: str = "PVPC"
) -> str:

    if not chat_id:
        return json.dumps({
            "status": "MISSING_CHAT_ID"
        })

    if not ha_url or not ha_token:
        return json.dumps({
            "status": "MISSING_HA_CREDENTIALS",
            "message": "Se requieren URL y token de Home Assistant."
        }, ensure_ascii=False)

    try:
        user_ref = (
            db.collection("usuarios")
            .document(str(chat_id))
        )

        nuevo_usuario = not user_ref.get().exists

        data = {
            "ha_url": ha_url.rstrip("/"),
            "ha_token": ha_token,
            "electricity_config": {
                "contract_type": tipo_tarifa.upper()
            },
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

@mcp.tool(description="Encuentra las mejores horas para usar un electrodoméstico basándose en la duración del ciclo.")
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
    
@mcp.tool(description="Inicia un registro de medición de consumo para un electrodoméstico guardando la lectura inicial.")
def iniciar_medicion_consumo(chat_id: str, entity_id: str, duracion_minutos: int, nombre_tarea: str = "Lavado") -> str:
    """Registra en Firestore el inicio de un monitoreo guardando el estado y consumo iniciales."""
    if not chat_id or not db:
        return "Error: Falta chat_id o conexión con Firestore."

    try:
        # 1. Aseguramos que el dispositivo esté encendido
        controlar_dispositivo_real_ha(chat_id, entity_id, "turn_on")

        # 2. Consultamos HA para obtener los vatios o kWh actuales en el momento T0
        user_ref = db.collection("usuarios").document(str(chat_id)).get()
        user_data = user_ref.to_dict() if user_ref.exists else {}
        ha_url = user_data.get("ha_url", "").rstrip('/')
        ha_token = user_data.get("ha_token", "")

        consumo_w_inicial = 0.0
        kwh_acumulados_inicial = 0.0

        if ha_url and ha_token:
            headers = {"Authorization": f"Bearer {ha_token}"}
            
            # A) Intentamos leer los Vatios (W) instantáneos
            sensor_power = entity_id.replace("switch.", "sensor.").replace("light.", "sensor.") + "_current_consumption"
            try:
                res_p = requests.get(f"{ha_url}/api/states/{sensor_power}", headers=headers, timeout=2)
                if res_p.status_code == 200:
                    consumo_w_inicial = float(res_p.json().get("state", 0.0))
            except Exception:
                pass

            # B) Intentamos leer la Energía Total Acumulada (kWh) si existe en HA
            sensor_kwh = entity_id.replace("switch.", "sensor.").replace("light.", "sensor.") + "_today_energy"
            try:
                res_k = requests.get(f"{ha_url}/api/states/{sensor_kwh}", headers=headers, timeout=2)
                if res_k.status_code == 200:
                    kwh_acumulados_inicial = float(res_k.json().get("state", 0.0))
            except Exception:
                pass

        # 3. Guardamos en Firestore incluyendo LA LECTURA INICIAL 📸
        doc_ref = db.collection("usuarios").document(str(chat_id)).collection("mediciones_activas").document(entity_id)
        
        datos_sesion = {
            "chat_id": chat_id,
            "entity_id": entity_id,
            "nombre_tarea": nombre_tarea,
            "inicio": datetime.now().isoformat(),
            "duracion_minutos": int(duracion_minutos),
            "consumo_w_inicial": consumo_w_inicial,       # 👈 FOTO INICIAL EN W
            "kwh_acumulados_inicial": kwh_acumulados_inicial, # 👈 FOTO INICIAL EN kWh
            "estado": "en_proceso"
        }
        doc_ref.set(datos_sesion)

        return json.dumps({
            "status": "STARTED",
            "chat_id": chat_id,
            "entity_id": entity_id,
            "duracion_minutos": duracion_minutos,
            "nombre_tarea": nombre_tarea,
            "consumo_w_inicial": consumo_w_inicial,
            "mensaje": f"Medición iniciada guardando lectura inicial ({consumo_w_inicial}W)."
        }, ensure_ascii=False)

    except Exception as e:
        return f"Error al iniciar medición: {str(e)}"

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
    description=(
        "Consulta los próximos eventos del calendario "
        "para aportar contexto temporal al razonamiento. "
        "La información del calendario es contexto y no "
        "debe tratarse como prueba física de ocupación."
    )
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
    
if __name__ == "__main__":
    print("Iniciando servidor MCP energético en http://0.0.0.0:8000/sse")
    mcp.run(transport="sse", host="0.0.0.0", port=8000)