"""Inventory assistant for Carla: a hand-written AI agent loop (no agent framework).

Observe -> Think -> Act -> Update -> Repeat

- Observe: read Carla's message from the terminal.
- Think:   send the full conversation plus the tool definitions to the LLM (Groq).
- Act:     if the LLM picks a tool, call the matching endpoint of the inventory API.
- Update:  add the tool result to the conversation so the LLM can use it.
- Repeat:  until the LLM answers without asking for more tools.

Every event is appended to conversation_log.csv (actor, message, tool_call, timestamp).

Run the API first (uvicorn api.app:app --reload), then: python agent.py
"""

from __future__ import annotations

import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

API_BASE_URL = os.getenv("INVENTORY_API_URL", "http://127.0.0.1:8000")
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
LOG_PATH = Path(os.getenv("CONVERSATION_LOG", ROOT / "conversation_log.csv"))
LOG_FIELDS = ["actor", "message", "tool_call", "timestamp"]
MAX_STEPS = 8  # safety limit for tool calls inside a single user turn
EXIT_WORDS = {"exit", "quit", "salir", "adios", "adiós", "bye"}

SYSTEM_PROMPT = """You are the inventory assistant of a family-run coffee-shop supply store with two shops.
The owner, Carla, talks to you in Spanish or English. Always reply in the language she used.

You manage stock ONLY through the tools. Never invent products, ids or quantities.

How to work:
- To change the stock of a product you need its id: call list_inventory first and match the product by name
  (ignore case, accents, singular/plural and small wording differences, e.g. "leche de avena" = "Oat milk",
  "arábica" = "Arabica coffee beans").
- Deliveries / stock arriving ("llegaron", "received", "entraron") -> update_stock with a POSITIVE delta.
- Sales or usage ("vendimos", "sold", "gastamos", "used") -> update_stock with a NEGATIVE delta.
- If the product does not exist and Carla is receiving it, ask whether to create it (or create it with
  add_product when she clearly asks to add a new product). Always include the unit (units, kg, litres, bags, bottles, boxes...).
- "What is running low?" / "¿qué está por agotarse?" -> get_low_stock_alerts.
- If a tool returns an error, explain it plainly and suggest what to do. Do not retry the same failing call.
- If a request is ambiguous (two products could match), ask a short question instead of guessing.

Answer like a helpful colleague: short, clear, with the product name, the change and the new quantity.
No tables unless she asks for the full list."""

TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_inventory",
            "description": "Get every product in the inventory with its id, name, current quantity and unit. "
            "Use it to find a product's id before updating its stock, or when Carla asks what is in stock.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_product",
            "description": "Create a NEW product that is not in the inventory yet. "
            "Do not use it for products that already exist; use update_stock for those.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Product name, e.g. 'Oat milk'"},
                    "quantity": {"type": "number", "minimum": 0, "description": "Starting stock"},
                    "unit": {
                        "type": "string",
                        "description": "Unit of measure: units, kg, litres, bags, bottles, boxes...",
                    },
                },
                "required": ["name", "quantity", "unit"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_stock",
            "description": "Change the stock of an existing product by a delta. "
            "Positive delta = delivery received. Negative delta = sale or usage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_id": {"type": "integer", "description": "Product id from list_inventory"},
                    "delta": {
                        "type": "number",
                        "description": "Amount to add (positive) or remove (negative). Never 0.",
                    },
                },
                "required": ["product_id", "delta"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_low_stock_alerts",
            "description": "Get the products whose quantity is below a threshold (default 10). "
            "Use it when Carla asks what is running low or about to run out.",
            "parameters": {
                "type": "object",
                "properties": {
                    "threshold": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                        "description": "Optional custom threshold. Leave it out to use the default (10).",
                    }
                },
                "additionalProperties": False,
            },
        },
    },
]


# --------------------------------------------------------------------------
# Conversation log (append-only)
# --------------------------------------------------------------------------
class ConversationLog:
    def __init__(self, path: Path = LOG_PATH):
        self.path = Path(path)

    def write(self, actor: str, message: str, tool_call: str = "") -> None:
        new_file = not self.path.exists() or self.path.stat().st_size == 0
        with self.path.open("a", newline="", encoding="utf-8") as handle:  # "a": never overwrite
            writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
            if new_file:
                writer.writeheader()
            writer.writerow(
                {
                    "actor": actor,
                    "message": message,
                    "tool_call": tool_call,
                    "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
            )


# --------------------------------------------------------------------------
# Tools -> API endpoints
# --------------------------------------------------------------------------
class InventoryTools:
    """Maps each tool name to an HTTP call on the inventory API."""

    def __init__(self, http: httpx.Client):
        self.http = http
        self.handlers: dict[str, Callable[[dict], httpx.Response]] = {
            "list_inventory": lambda args: self.http.get("/inventory"),
            "add_product": lambda args: self.http.post(
                "/inventory",
                json={"name": args["name"], "quantity": args["quantity"], "unit": args["unit"]},
            ),
            "update_stock": lambda args: self.http.patch(
                f"/inventory/{int(args['product_id'])}", json={"delta": args["delta"]}
            ),
            "get_low_stock_alerts": lambda args: self.http.get(
                "/inventory/alerts",
                params={"threshold": args["threshold"]} if args.get("threshold") else None,
            ),
        }

    def run(self, name: str, arguments: dict) -> dict:
        handler = self.handlers.get(name)
        if handler is None:
            return {"error": f"Unknown tool '{name}'"}
        try:
            response = handler(arguments)
        except KeyError as exc:
            return {"error": f"Missing argument {exc} for tool '{name}'"}
        except httpx.HTTPError as exc:
            return {"error": f"Inventory API not reachable: {exc.__class__.__name__}"}
        try:
            body = response.json()
        except ValueError:
            body = response.text
        if response.is_success:
            return {"status": response.status_code, "data": body}
        detail = body.get("detail") if isinstance(body, dict) else body
        return {"status": response.status_code, "error": detail}


# --------------------------------------------------------------------------
# The agent loop
# --------------------------------------------------------------------------
class InventoryAgent:
    def __init__(self, llm, tools: InventoryTools, log: ConversationLog, model: str = MODEL):
        self.llm = llm
        self.tools = tools
        self.log = log
        self.model = model
        today = datetime.now().strftime("%Y-%m-%d")
        # Full session history, kept in memory so the LLM can use earlier turns.
        self.messages: list[dict[str, Any]] = [
            {"role": "system", "content": f"{SYSTEM_PROMPT}\nToday is {today}."}
        ]

    def handle(self, user_text: str) -> str:
        # Observe
        self.messages.append({"role": "user", "content": user_text})
        self.log.write("user", user_text)

        for _ in range(MAX_STEPS):
            # Think
            completion = self.llm.chat.completions.create(
                model=self.model,
                messages=self.messages,
                tools=TOOLS,
                tool_choice="auto",
                temperature=0.2,
            )
            message = completion.choices[0].message
            tool_calls = message.tool_calls or []

            if not tool_calls:
                # Final answer: no pending tool calls, the turn ends cleanly.
                answer = (message.content or "").strip() or "(no answer)"
                self.messages.append({"role": "assistant", "content": answer})
                self.log.write("agent", answer)
                return answer

            # Keep the assistant's tool request in the history (required by the API format).
            self.messages.append(
                {
                    "role": "assistant",
                    "content": message.content or "",
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {"name": call.function.name, "arguments": call.function.arguments},
                        }
                        for call in tool_calls
                    ],
                }
            )

            for call in tool_calls:
                name = call.function.name
                raw_args = call.function.arguments or "{}"
                self.log.write("agent", raw_args, tool_call=name)
                # Act
                try:
                    arguments = json.loads(raw_args)
                    if not isinstance(arguments, dict):
                        raise ValueError
                except ValueError:
                    result: dict = {"error": "Tool arguments were not a valid JSON object"}
                else:
                    result = self.tools.run(name, arguments)
                result_text = json.dumps(result, ensure_ascii=False)
                self.log.write("tool", result_text, tool_call=name)
                # Update: inject the result back into the conversation
                self.messages.append({"role": "tool", "tool_call_id": call.id, "content": result_text})
            # Repeat

        answer = "I could not finish that request in a reasonable number of steps. Could you rephrase it?"
        self.messages.append({"role": "assistant", "content": answer})
        self.log.write("agent", answer)
        return answer


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_llm():
    from openai import OpenAI

    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise SystemExit("GROQ_API_KEY is missing. Add it to the .env file (see .env.example).")
    return OpenAI(api_key=api_key, base_url=GROQ_BASE_URL)


def run_cli(agent: InventoryAgent, read: Callable[[str], str] = input, write: Callable[[str], None] = print) -> None:
    write("Inventory assistant ready. Talk to it in Spanish or English. Type 'salir' or 'exit' to finish.\n")
    while True:
        try:
            text = read("Carla > ").strip()
        except (EOFError, KeyboardInterrupt):
            write("\nSession closed. The conversation is saved in conversation_log.csv.")
            return
        if not text:
            continue
        if text.lower() in EXIT_WORDS:
            write("Session closed. The conversation is saved in conversation_log.csv.")
            return
        try:
            reply = agent.handle(text)
        except Exception as exc:  # LLM/network errors should not crash the session
            reply = f"Sorry, I could not reach the AI service ({exc.__class__.__name__}). Please try again."
            agent.log.write("agent", reply)
        write(f"Agent > {reply}\n")


def main() -> int:
    http = httpx.Client(base_url=API_BASE_URL, timeout=10)
    try:
        http.get("/inventory").raise_for_status()
    except httpx.HTTPError:
        print(
            f"Cannot reach the inventory API at {API_BASE_URL}.\n"
            "Start it first in another terminal:  uv run uvicorn api.app:app --reload",
            file=sys.stderr,
        )
        return 1
    agent = InventoryAgent(build_llm(), InventoryTools(http), ConversationLog())
    try:
        run_cli(agent)
    finally:
        http.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
