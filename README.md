# AI Inventory Agent — Coffee Supply Store

Conversational inventory assistant for Carla's family-run coffee-shop supply store. Carla talks to it in plain Spanish or English ("acaban de llegar 30 unidades de leche de avena", "we sold 12 bags of arabica today", "¿qué productos están por agotarse?") and it updates and checks the stock for her.

🇪🇸 [Leer en español](./README.es.md)

It has two parts that run together:

| Part | File | What it does |
|---|---|---|
| Inventory API | `api/app.py` (+ `api/store.py`) | FastAPI service. Stores products in `products.csv`, so data survives restarts. |
| AI agent | `agent.py` | Hand-written agent loop (no agent framework). Uses the API endpoints as tools and logs every event to `conversation_log.csv`. |

## Setup

```bash
uv sync                      # installs fastapi, uvicorn, openai, python-dotenv, httpx (+ pytest for tests)
cp .env.example .env         # then paste your Groq key into GROQ_API_KEY
```

`.env` is in `.gitignore`: the key is never committed.

## How to start both processes

You need **two terminals** open at the same time. Start the API first.

```bash
# Terminal 1: inventory API (http://127.0.0.1:8000, docs at /docs)
uv run uvicorn api.app:app --reload

# Terminal 2: the agent
uv run python agent.py
```

Type your messages after `Carla >`. Type `salir` or `exit` (or press Ctrl + C) to end the session.

**Stopping:** press Ctrl + C in each terminal, first the agent, then the API. `conversation_log.csv` is written line by line, so nothing is lost if you stop in the middle.

**Restarting the agent:** run `uv run python agent.py` again in Terminal 2. The API does not need a restart. A new session starts, and new rows are appended to `conversation_log.csv`; earlier sessions are never overwritten.

If the API is not running, the agent says so and exits instead of failing silently.

## API

| Method | Path | Body / query | Success | Errors |
|---|---|---|---|---|
| GET | `/inventory` | | 200, list of products | |
| POST | `/inventory` | `{"name", "quantity", "unit"}` | 201, created product | 409 name already exists, 422 invalid data |
| PATCH | `/inventory/{product_id}` | `{"delta": 30}` (positive = delivery, negative = sale) | 200, updated product | 404 unknown id, 400 would leave negative stock, 422 delta 0 or invalid |
| GET | `/inventory/alerts` | `?threshold=10` (optional, default 10) | 200, `{threshold, count, products}` with quantity below the threshold | 422 threshold ≤ 0 |

Each product has `id`, `name`, `quantity` and `unit` (units, kg, litres, bags, bottles, boxes...). The first run creates `products.csv` with a starting catalog of 12 coffee-shop supplies. Writes go to a temporary file that then replaces `products.csv`, so an interrupted write cannot corrupt it.

## The agent loop

```text
Observe  -> read Carla's message from the terminal
Think    -> send the whole conversation + the tool definitions to the LLM (Groq, openai/gpt-oss-20b)
Act      -> if the LLM chose a tool, call the matching API endpoint
Update   -> add the tool result to the conversation
Repeat   -> until the LLM answers with no pending tool calls (max 8 steps per message)
```

| Tool | Endpoint | Parameters |
|---|---|---|
| `list_inventory` | `GET /inventory` | none |
| `add_product` | `POST /inventory` | `name` (string), `quantity` (number ≥ 0), `unit` (string) |
| `update_stock` | `PATCH /inventory/{product_id}` | `product_id` (integer), `delta` (number) |
| `get_low_stock_alerts` | `GET /inventory/alerts` | `threshold` (number > 0, optional) |

- The full message history is kept in memory for the whole session, so follow-up questions work ("and now what's running low?").
- API errors (unknown product, not enough stock...) go back to the LLM as tool results, so it can explain them to Carla instead of crashing.
- The LLM is called through the `openai` library pointed at Groq's OpenAI-compatible endpoint. No LangChain, LlamaIndex, AutoGen or any other agent framework.

## Conversation log

`conversation_log.csv` gets one row per event:

| Field | Value |
|---|---|
| `actor` | `user`, `agent` or `tool` |
| `message` | Carla's text, the agent's answer, the tool arguments (JSON) or the tool result (JSON) |
| `tool_call` | Tool name for tool calls and tool results, empty otherwise |
| `timestamp` | ISO 8601, UTC |

The file is opened in append mode only: every session adds rows and the header is written once.

## Example session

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

23 tests, no API key needed (the LLM is replaced by a scripted fake, and the API runs in-process on a temporary CSV):

- **API:** every endpoint, status codes and messages, negative stock, duplicates, custom alert threshold, decimal quantities, and data surviving a restart.
- **Agent loop:** the right endpoint is called for each tool; tool results are injected before the next LLM call; multi-step turns (add a product, then ask for alerts); history kept between turns; API errors and malformed tool arguments handled; step limit; append-only log across sessions.
- **CLI:** reads input, prints answers, exits cleanly, survives an LLM failure, and stops with a clear message when the API is down.

## Project structure

```text
.
├── api/
│   ├── app.py          # FastAPI endpoints
│   └── store.py        # products.csv read/write
├── agent.py            # agent loop, tools, CLI, conversation log
├── tests/
│   ├── test_api.py
│   └── test_agent.py
├── products.csv        # inventory data (created on first run)
├── conversation_log.csv# append-only conversation log (created by the agent)
├── .env.example
└── pyproject.toml
```
