"""Agent tests with a scripted fake LLM and the real API (in-process).

They check that the loop calls the right endpoints, injects tool results back
into the conversation, handles multi-step turns, ends cleanly, and that the
conversation log is append-only across sessions.
"""

import csv
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agent as agent_module
from agent import ConversationLog, InventoryAgent, InventoryTools, run_cli
from api.app import create_app


def tool_call(call_id, name, args):
    return SimpleNamespace(id=call_id, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def reply(content=None, calls=None):
    message = SimpleNamespace(content=content, tool_calls=calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class FakeLLM:
    """Returns scripted completions and records what the agent sent each time."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs["messages"])))
        assert kwargs["tools"] == agent_module.TOOLS
        return self.script.pop(0)


@pytest.fixture
def api(tmp_path):
    return TestClient(create_app(tmp_path / "products.csv"))


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "conversation_log.csv"


def make_agent(script, api, log_path):
    llm = FakeLLM(script)
    return InventoryAgent(llm, InventoryTools(api), ConversationLog(log_path)), llm


def read_log(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_tools_are_typed_and_described():
    names = {t["function"]["name"] for t in agent_module.TOOLS}
    assert names == {"list_inventory", "add_product", "update_stock", "get_low_stock_alerts"}
    for tool in agent_module.TOOLS:
        fn = tool["function"]
        assert fn["description"] and fn["parameters"]["type"] == "object"
        for prop in fn["parameters"]["properties"].values():
            assert prop["type"] in {"string", "number", "integer"} and prop["description"]


def test_delivery_runs_list_then_update_and_injects_results(api, log_path):
    script = [
        reply(calls=[tool_call("c1", "list_inventory", {})]),
        reply(calls=[tool_call("c2", "update_stock", {"product_id": 4, "delta": 30})]),
        reply(content="Listo: Oat milk pasa a 48 litros."),
    ]
    agent, llm = make_agent(script, api, log_path)

    answer = agent.handle("acaban de llegar 30 unidades de leche de avena")

    assert answer == "Listo: Oat milk pasa a 48 litros."
    oat = next(p for p in api.get("/inventory").json() if p["id"] == 4)
    assert oat["quantity"] == 48
    # Update step: the list result was in the context before the LLM chose update_stock
    second_request = llm.requests[1]
    assert second_request[-1]["role"] == "tool" and "Oat milk" in second_request[-1]["content"]
    # ... and the update result was in the context before the final answer
    assert '"quantity": 48' in llm.requests[2][-1]["content"]

    rows = read_log(log_path)
    assert [r["actor"] for r in rows] == ["user", "agent", "tool", "agent", "tool", "agent"]
    assert [r["tool_call"] for r in rows] == ["", "list_inventory", "list_inventory", "update_stock", "update_stock", ""]
    assert all(r["timestamp"] for r in rows)


def test_multi_step_add_then_alerts_in_one_session(api, log_path):
    script = [
        reply(calls=[tool_call("a1", "add_product", {"name": "Chai concentrate", "quantity": 4, "unit": "litres"})]),
        reply(content="Added Chai concentrate (4 litres)."),
        reply(calls=[tool_call("a2", "get_low_stock_alerts", {})]),
        reply(content="Running low: ... Chai concentrate (4 litres)."),
    ]
    agent, llm = make_agent(script, api, log_path)
    agent.handle("add chai concentrate, 4 litres")
    agent.handle("what is running low?")

    alerts_result = llm.requests[3][-1]["content"]
    assert "Chai concentrate" in alerts_result
    # History is kept: the second turn still contains the first one
    assert any(m.get("content") == "add chai concentrate, 4 litres" for m in llm.requests[2])


def test_api_errors_are_returned_to_the_llm_not_raised(api, log_path):
    script = [
        reply(calls=[tool_call("e1", "update_stock", {"product_id": 12, "delta": -50})]),
        reply(content="There are only 3 boxes of paper filters."),
    ]
    agent, llm = make_agent(script, api, log_path)
    agent.handle("we used 50 boxes of filters")
    injected = json.loads(llm.requests[1][-1]["content"])
    assert injected["status"] == 400 and "Not enough stock" in injected["error"]


def test_bad_tool_arguments_do_not_crash(api, log_path):
    bad = SimpleNamespace(id="b1", function=SimpleNamespace(name="update_stock", arguments="not json"))
    script = [reply(calls=[bad]), reply(content="Could you repeat that?")]
    agent, llm = make_agent(script, api, log_path)
    assert agent.handle("??") == "Could you repeat that?"
    assert "valid JSON" in llm.requests[1][-1]["content"]


def test_loop_stops_after_max_steps(api, log_path, monkeypatch):
    monkeypatch.setattr(agent_module, "MAX_STEPS", 2)
    script = [reply(calls=[tool_call(f"x{i}", "list_inventory", {})]) for i in range(2)]
    agent, _ = make_agent(script, api, log_path)
    assert "reasonable number of steps" in agent.handle("loop forever")


def test_log_is_append_only_across_sessions(api, log_path):
    for session in range(2):
        agent, _ = make_agent([reply(content=f"hello {session}")], api, log_path)
        agent.handle(f"hi {session}")
    rows = read_log(log_path)
    assert [r["message"] for r in rows] == ["hi 0", "hello 0", "hi 1", "hello 1"]
    assert log_path.read_text(encoding="utf-8").count("actor,message,tool_call,timestamp") == 1


def test_cli_reads_input_prints_answers_and_exits(api, log_path):
    agent, _ = make_agent([reply(content="Tenemos 12 productos.")], api, log_path)
    inputs = iter(["", "¿cuántos productos hay?", "salir"])
    output = []
    run_cli(agent, read=lambda prompt: next(inputs), write=output.append)
    assert any("Tenemos 12 productos." in line for line in output)
    assert "Session closed" in output[-1]


def test_cli_survives_llm_failure(api, log_path):
    class Broken:
        chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **k: (_ for _ in ()).throw(TimeoutError())))

    agent = InventoryAgent(Broken(), InventoryTools(api), ConversationLog(log_path))
    inputs = iter(["hola", "exit"])
    output = []
    run_cli(agent, read=lambda prompt: next(inputs), write=output.append)
    assert any("could not reach the AI service" in line for line in output)


def test_main_exits_when_api_is_down(monkeypatch, capsys):
    monkeypatch.setattr(agent_module, "API_BASE_URL", "http://127.0.0.1:9")
    assert agent_module.main() == 1
    assert "Start it first" in capsys.readouterr().err
