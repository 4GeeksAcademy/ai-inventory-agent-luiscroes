import pytest
from fastapi.testclient import TestClient

from api.app import create_app


@pytest.fixture
def csv_path(tmp_path):
    return tmp_path / "products.csv"


@pytest.fixture
def client(csv_path):
    return TestClient(create_app(csv_path))


def find(client, name):
    return next(p for p in client.get("/inventory").json() if p["name"] == name)


def test_seed_catalog_is_created(client, csv_path):
    products = client.get("/inventory").json()
    assert csv_path.exists()
    assert len(products) == 12
    assert {"id", "name", "quantity", "unit"} <= set(products[0])


def test_add_product_returns_201_and_new_id(client):
    response = client.post("/inventory", json={"name": "Chai concentrate", "quantity": 6, "unit": "litres"})
    assert response.status_code == 201
    assert response.json() == {"id": 13, "name": "Chai concentrate", "quantity": 6, "unit": "litres"}


def test_duplicate_name_is_409(client):
    response = client.post("/inventory", json={"name": "oat MILK", "quantity": 1, "unit": "litres"})
    assert response.status_code == 409
    assert "already exists" in response.json()["detail"]


@pytest.mark.parametrize(
    "payload",
    [{"name": "", "quantity": 1, "unit": "kg"}, {"name": "X", "quantity": -1, "unit": "kg"}, {"name": "X", "unit": "kg"}],
)
def test_invalid_product_is_422(client, payload):
    assert client.post("/inventory", json=payload).status_code == 422


def test_delivery_and_sale_update_stock(client):
    oat = find(client, "Oat milk")
    assert client.patch(f"/inventory/{oat['id']}", json={"delta": 30}).json()["quantity"] == 48
    arabica = find(client, "Arabica coffee beans 1 kg")
    assert client.patch(f"/inventory/{arabica['id']}", json={"delta": -12}).json()["quantity"] == 12


def test_unknown_product_is_404(client):
    response = client.patch("/inventory/999", json={"delta": 5})
    assert response.status_code == 404
    assert "not found" in response.json()["detail"]


def test_negative_stock_is_rejected_with_400(client):
    filters = find(client, "Paper filters")
    response = client.patch(f"/inventory/{filters['id']}", json={"delta": -50})
    assert response.status_code == 400
    assert "Not enough stock" in response.json()["detail"]
    assert find(client, "Paper filters")["quantity"] == filters["quantity"]


def test_zero_delta_is_422(client):
    assert client.patch("/inventory/1", json={"delta": 0}).status_code == 422


def test_alerts_default_and_custom_threshold(client):
    default = client.get("/inventory/alerts").json()
    assert default["threshold"] == 10
    assert all(p["quantity"] < 10 for p in default["products"])
    assert default["count"] == 5
    custom = client.get("/inventory/alerts", params={"threshold": 20}).json()
    assert custom["count"] > default["count"]
    assert client.get("/inventory/alerts", params={"threshold": 0}).status_code == 422


def test_data_survives_a_restart(csv_path):
    first = TestClient(create_app(csv_path))
    first.post("/inventory", json={"name": "Matcha powder", "quantity": 2, "unit": "kg"})
    first.patch("/inventory/1", json={"delta": -4})
    restarted = TestClient(create_app(csv_path))
    names = {p["name"]: p["quantity"] for p in restarted.get("/inventory").json()}
    assert names["Matcha powder"] == 2
    assert names["Arabica coffee beans 1 kg"] == 20


def test_decimal_quantities_are_kept(client):
    sugar = find(client, "Cane sugar")
    assert client.patch(f"/inventory/{sugar['id']}", json={"delta": -2.5}).json()["quantity"] == 12.5
