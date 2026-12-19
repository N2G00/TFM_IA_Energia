# Agente de IA con MCP para el hogar inteligente

**Caso de uso: gestión energética y seguridad del hogar.** Trabajo final del **Máster en Desarrollo de Software** (Universidad de Granada, especialidad IoT), 2025–2026.

Un agente basado en **LLMs** que razona sobre datos de sensores y dispositivos reales y actúa sobre ellos a través de un **servidor MCP en Python**, con el usuario al otro lado de **Telegram**. Elegí la energía del hogar como problema real sobre el que construir; la arquitectura (agente + herramientas MCP + motor de eventos + orquestación con n8n) es reutilizable en otros dominios.

## Qué demuestra este proyecto

- **Diseño de herramientas para agentes de IA.** Un servidor MCP ([FastMCP](https://gofastmcp.com)) con 26 herramientas para que un agente consulte y controle sistemas externos (aquí, Home Assistant): estado y control de entidades, perfil del hogar, mediciones, tareas programadas, etc.
- **Agentes con LLMs orquestados con n8n**, con confirmación explícita del usuario (botones Sí/No en Telegram) antes de ejecutar cualquier acción.
- **Un motor proactivo multiusuario.** Un proceso que corre de forma continua, se conecta por WebSocket al Home Assistant de cada usuario, clasifica cada sensor por capacidad (energía, confort, seguridad: humo, fugas, gas, CO) y avisa sin que nadie pregunte.
- **Integración de datos y servicios externos:** API de precios de electricidad (ESIOS), calendario del usuario y análisis de facturas con un flujo de n8n, con los datos guardados en **Cloud Firestore**.
- **Arquitectura multiusuario**, con la configuración de Home Assistant independiente por usuario.

### El caso de uso: energía del hogar

El agente cruza el precio de la electricidad, el estado de los sensores, la temperatura y el calendario del usuario; calcula el mejor horario para consumir y propone acciones de ahorro. También compara las facturas con el histórico del hogar y genera un informe en lenguaje natural.

## Arquitectura

`server.py` lanza tres cosas a la vez, en el mismo proceso:

1. **Monitor de mediciones** (`services/measurements.py`): mediciones puntuales pedidas por el usuario.
2. **Servidor MCP** (SSE, puerto 8000): expone las herramientas que usa el orquestador (n8n / Telegram) cuando el usuario conversa con el asistente.
3. **Motor proactivo** (`engine/main.py`): detecta situaciones y avisa sin que nadie pregunte.

Los modelos de lenguaje no están en este repositorio: se invocan a través de **webhooks de n8n** (Scene Sentinel, energy signal, notificaciones, clasificador de onboarding…).

```
Telegram ⇄ n8n ⇄ servidor MCP (server.py) ⇄ Home Assistant
                        │
                        └── Firestore (usuarios y datos del hogar)
```

**Tecnologías:** Python, FastMCP, LLMs vía n8n, Home Assistant (WebSocket y REST), Cloud Firestore, ESIOS API, Telegram, Docker.

## Demostraciones

Capturas de pantalla y ejemplos reales del funcionamiento en mi perfil de LinkedIn: [linkedin.com/in/rafael-bahij](https://linkedin.com/in/rafael-bahij).

## Requisitos

- Python 3 (desarrollado y probado con 3.14)
- Un **Home Assistant** accesible (por ejemplo en `http://localhost:8123`); en desarrollo se ejecuta en Docker
- **n8n** con los flujos del proyecto activos (también en Docker)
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
| `semantic.py` | Clasificación de sensores por capacidad y categoría (energía, confort, seguridad…) |
| `device_profiles.py`, `device_onboarding.py` | Perfiles de dispositivos e incorporación de dispositivos nuevos |
| `decision.py`, `policy_engine.py`, `notification_policy.py` | Decisión y políticas de notificación |
| `tests/` | Pruebas |

## Seguridad

- No subas `.env` ni `credenciales_google.json`.
- Si una clave se ha expuesto alguna vez, genera una nueva y revoca la anterior.
- Los tokens de Home Assistant se guardan en Firestore, no en el código.
