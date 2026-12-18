# Agente de Inventario con IA — Tienda de suministros para cafeterías

Asistente de inventario conversacional para la tienda familiar de suministros para cafeterías de Carla. Carla le habla en español o inglés normal ("acaban de llegar 30 unidades de leche de avena", "vendimos 12 bolsas de arábica hoy", "¿qué productos están por agotarse?") y el sistema actualiza y consulta el stock por ella.

🇬🇧 [Read in English](./README.md)

Tiene dos partes que funcionan juntas:

| Parte | Fichero | Qué hace |
|---|---|---|
| API de inventario | `api/app.py` (+ `api/store.py`) | Servicio FastAPI. Guarda los productos en `products.csv`, así que los datos sobreviven a los reinicios. |
| Agente de IA | `agent.py` | Bucle de agente escrito a mano (sin frameworks de agentes). Usa los endpoints de la API como tools y registra cada evento en `conversation_log.csv`. |

## Instalación

```bash
uv sync                      # instala fastapi, uvicorn, openai, python-dotenv, httpx (+ pytest para los tests)
cp .env.example .env         # y pega tu clave de Groq en GROQ_API_KEY
```

`.env` está en el `.gitignore`: la clave nunca se sube al repositorio.

## Cómo arrancar los dos procesos

Necesitas **dos terminales** abiertos a la vez. Arranca primero la API.

```bash
# Terminal 1: API de inventario (http://127.0.0.1:8000, documentación en /docs)
uv run uvicorn api.app:app --reload

# Terminal 2: el agente
uv run python agent.py
```

Escribe tus mensajes después de `Carla >`. Escribe `salir` o `exit` (o pulsa Ctrl + C) para terminar la sesión.

**Detener:** pulsa Ctrl + C en cada terminal, primero el agente y luego la API. `conversation_log.csv` se escribe línea a línea, así que no se pierde nada si paras a mitad de sesión.

**Relanzar el agente:** vuelve a ejecutar `uv run python agent.py` en el Terminal 2. No hace falta reiniciar la API. Empieza una sesión nueva y sus filas se añaden a `conversation_log.csv`; las sesiones anteriores nunca se sobrescriben.

Si la API no está en marcha, el agente lo avisa y se cierra en lugar de fallar en silencio.

## API

| Método | Ruta | Cuerpo / consulta | Éxito | Errores |
|---|---|---|---|---|
| GET | `/inventory` | | 200, lista de productos | |
| POST | `/inventory` | `{"name", "quantity", "unit"}` | 201, producto creado | 409 el nombre ya existe, 422 datos no válidos |
| PATCH | `/inventory/{product_id}` | `{"delta": 30}` (positivo = entrada, negativo = venta) | 200, producto actualizado | 404 id desconocido, 400 dejaría stock negativo, 422 delta 0 o no válido |
| GET | `/inventory/alerts` | `?threshold=10` (opcional, 10 por defecto) | 200, `{threshold, count, products}` con cantidad por debajo del umbral | 422 umbral ≤ 0 |

Cada producto tiene `id`, `name`, `quantity` y `unit` (unidades, kg, litros, bolsas, botellas, cajas...). La primera ejecución crea `products.csv` con un catálogo inicial de 12 suministros para cafetería. Las escrituras van a un fichero temporal que luego sustituye a `products.csv`, así que una escritura interrumpida no puede corromperlo.

## El bucle del agente

```text
Observar   -> leer el mensaje de Carla en el terminal
Pensar     -> enviar toda la conversación + las definiciones de tools al LLM (Groq, openai/gpt-oss-20b)
Actuar     -> si el LLM eligió una tool, llamar al endpoint correspondiente de la API
Actualizar -> añadir el resultado de la tool a la conversación
Repetir    -> hasta que el LLM responda sin llamadas a tools pendientes (máximo 8 pasos por mensaje)
```

| Tool | Endpoint | Parámetros |
|---|---|---|
| `list_inventory` | `GET /inventory` | ninguno |
| `add_product` | `POST /inventory` | `name` (texto), `quantity` (número ≥ 0), `unit` (texto) |
| `update_stock` | `PATCH /inventory/{product_id}` | `product_id` (entero), `delta` (número) |
| `get_low_stock_alerts` | `GET /inventory/alerts` | `threshold` (número > 0, opcional) |

- El historial completo de mensajes se mantiene en memoria durante toda la sesión, así que las preguntas de seguimiento funcionan ("¿y ahora qué está por agotarse?").
- Los errores de la API (producto desconocido, stock insuficiente...) vuelven al LLM como resultado de la tool, para que se lo explique a Carla en lugar de romperse.
- El LLM se llama con la librería `openai` apuntando al endpoint compatible con OpenAI de Groq. Sin LangChain, LlamaIndex, AutoGen ni ningún otro framework de agentes.

## Registro de conversación

`conversation_log.csv` recibe una fila por evento:

| Campo | Valor |
|---|---|
| `actor` | `user`, `agent` o `tool` |
| `message` | El texto de Carla, la respuesta del agente, los argumentos de la tool (JSON) o su resultado (JSON) |
| `tool_call` | Nombre de la tool en llamadas y resultados; vacío en los demás casos |
| `timestamp` | ISO 8601, UTC |

El fichero solo se abre en modo de adición: cada sesión añade filas y la cabecera se escribe una sola vez.

## Ejemplo de sesión

```text
Carla > acaban de llegar 30 unidades de leche de avena
Agent > Hecho: Oat milk pasa de 18 a 48 litros.

Carla > vendimos 12 bolsas de arábica hoy
Agent > Anotado: Arabica coffee beans 1 kg baja de 24 a 12 bolsas.

Carla > ¿qué productos están por agotarse?
Agent > Por debajo de 10: Robusta (8 bolsas), Decaf (6 bolsas), Almond milk (9 litros),
        Vanilla syrup (5 botellas) y Paper filters (3 cajas).
```

## Tests

```bash
uv run pytest
```

23 tests que no necesitan clave de API (el LLM se sustituye por uno simulado con respuestas guionizadas y la API corre en el mismo proceso sobre un CSV temporal):

- **API:** todos los endpoints, códigos de estado y mensajes, stock negativo, duplicados, umbral de alertas personalizado, cantidades decimales y que los datos sobreviven a un reinicio.
- **Bucle del agente:** se llama al endpoint correcto para cada tool; los resultados se inyectan antes de la siguiente llamada al LLM; turnos de varios pasos (añadir un producto y luego pedir alertas); historial conservado entre turnos; errores de la API y argumentos de tool mal formados gestionados; límite de pasos; registro solo de adición entre sesiones.
- **CLI:** lee la entrada, imprime las respuestas, termina limpiamente, aguanta un fallo del LLM y se detiene con un mensaje claro si la API no está en marcha.

## Estructura del proyecto

```text
.
├── api/
│   ├── app.py          # endpoints FastAPI
│   └── store.py        # lectura/escritura de products.csv
├── agent.py            # bucle del agente, tools, CLI y registro
├── tests/
│   ├── test_api.py
│   └── test_agent.py
├── products.csv        # datos del inventario (se crea en la primera ejecución)
├── conversation_log.csv# registro de conversación solo de adición (lo crea el agente)
├── .env.example
└── pyproject.toml
```
