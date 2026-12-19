# TFM — Asistente energético inteligente para el hogar

Sistema que conecta **Home Assistant**, un servidor **MCP** y flujos de **n8n** (con modelos de lenguaje y Telegram) para razonar sobre el consumo eléctrico de una vivienda y proponer o ejecutar acciones de ahorro.

## Cómo funciona

`server.py` lanza tres cosas a la vez, en el mismo proceso:

1. **Monitor de mediciones** (`services/measurements.py`): mediciones puntuales pedidas por el usuario.
2. **Servidor MCP** (SSE, puerto 8000): expone las herramientas que usa el orquestador (n8n / Telegram) cuando el usuario conversa con el asistente.
3. **Motor proactivo** (`engine/main.py`): corre de forma continua, se conecta por WebSocket a Home Assistant de cada usuario registrado, detecta situaciones y avisa sin que nadie pregunte.

Los modelos de lenguaje no están en este repositorio: se invocan a través de **webhooks de n8n** (Scene Sentinel, energy signal, notificaciones, clasificador de onboarding…).

```
Telegram ⇄ n8n ⇄ servidor MCP (server.py) ⇄ Home Assistant
                        │
                        └── Firestore (usuarios y datos del hogar)
```

## Requisitos

- Python 3 (desarrollado y probado con 3.14)
- Un **Home Assistant** accesible (por ejemplo en `http://localhost:8123`)
- **n8n** con los flujos del proyecto activos
- Un proyecto de **Firebase / Firestore** y su clave de cuenta de servicio
- Clave de la API de **ESIOS** (precio de la luz)

## Instalación

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Configuración

Las credenciales **no están en el repositorio**. Hay que crear dos archivos locales:

1. **`.env`**: copia `.env.example` y rellena los valores (URLs de los webhooks de n8n, clave de ESIOS…).
2. **`credenciales_google.json`**: clave de cuenta de servicio de Firebase. Se descarga en *Firebase Console → Configuración del proyecto → Cuentas de servicio → Generar nueva clave privada*.

Ambos están en `.gitignore`. No los subas nunca.

### Datos en Firestore

Cada usuario es un documento de la colección `usuarios`, con su `chat_id` de Telegram como id. Entre otros campos, necesita:

| Campo | Contenido |
|---|---|
| `ha_url` | URL de su Home Assistant, por ejemplo `http://localhost:8123` |
| `ha_token` | Token de acceso de larga duración (Home Assistant → perfil → Seguridad) |

## Ejecución

```bash
source .venv/bin/activate
python server.py
```

Si todo va bien aparece `Iniciando servidor MCP energético en http://0.0.0.0:8000/sse`, y por cada usuario `Conexión autenticada` y `Motor energético activo`.

Si usas Telegram, n8n necesita ser alcanzable desde internet. En desarrollo se puede usar un túnel:

```bash
npx cloudflared tunnel --url http://127.0.0.1:5678
```

La URL `https://….trycloudflare.com` cambia en cada ejecución: hay que ponerla en `WEBHOOK_URL` de n8n y reiniciarlo.

## Estructura

| Ruta | Contenido |
|---|---|
| `server.py` | Punto de entrada: servidor MCP y arranque de los hilos |
| `engine/` | Motor proactivo: ingesta de eventos, estado, escenas, razonamiento |
| `services/` | Home Assistant, electricidad, hogar, facturación, programación, inteligencia de dispositivos |
| `device_profiles.py`, `device_onboarding.py` | Perfiles de dispositivos e incorporación de dispositivos nuevos |
| `decision.py`, `policy_engine.py`, `notification_policy.py` | Decisión y políticas de notificación |
| `tests/` | Pruebas |

## Seguridad

- No subas `.env` ni `credenciales_google.json`.
- Si una clave se ha expuesto alguna vez, genera una nueva y revoca la anterior.
- Los tokens de Home Assistant se guardan en Firestore, no en el código.
