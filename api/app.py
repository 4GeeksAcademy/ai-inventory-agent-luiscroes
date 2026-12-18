"""Inventory API for Carla's coffee-shop supply store.

Run with:  uvicorn api.app:app --reload
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator

from api.store import (
    DuplicateProduct,
    InsufficientStock,
    ProductNotFound,
    ProductStore,
)

load_dotenv()

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_THRESHOLD = float(os.getenv("LOW_STOCK_THRESHOLD", "10"))


class Product(BaseModel):
    id: int = Field(description="Unique product id")
    name: str = Field(description="Product name")
    quantity: float = Field(description="Units currently in stock")
    unit: str = Field(description="Unit of measure: units, kg, litres, bags...")


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80, examples=["Oat milk"])
    quantity: float = Field(ge=0, examples=[30])
    unit: str = Field(min_length=1, max_length=20, examples=["litres"])

    @field_validator("name", "unit")
    @classmethod
    def strip_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value


class StockChange(BaseModel):
    delta: float = Field(
        description="Positive for deliveries (stock in), negative for sales or usage (stock out)",
        examples=[30, -12],
    )

    @field_validator("delta")
    @classmethod
    def not_zero(cls, value: float) -> float:
        if value == 0:
            raise ValueError("delta must not be 0")
        return value


class Alerts(BaseModel):
    threshold: float
    count: int
    products: list[Product]


def create_app(products_path: str | Path | None = None) -> FastAPI:
    path = products_path or os.getenv("PRODUCTS_CSV") or ROOT / "products.csv"
    store = ProductStore(path)

    app = FastAPI(
        title="Coffee Supply Inventory API",
        version="1.0.0",
        description="Inventory for Carla's two coffee-shop supply stores. Data lives in products.csv.",
    )

    @app.get("/inventory", response_model=list[Product], summary="List all products")
    def list_inventory() -> list[dict]:
        return store.list()

    @app.post(
        "/inventory",
        response_model=Product,
        status_code=status.HTTP_201_CREATED,
        summary="Add a new product",
        responses={409: {"description": "A product with that name already exists"}},
    )
    def add_product(payload: ProductCreate) -> dict:
        try:
            return store.add(payload.name, payload.quantity, payload.unit)
        except DuplicateProduct:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A product named '{payload.name}' already exists. Update its stock instead.",
            )

    # Declared before /inventory/{product_id} routes so "alerts" is never read as an id.
    @app.get(
        "/inventory/alerts",
        response_model=Alerts,
        summary="Products below the low-stock threshold",
    )
    def low_stock_alerts(
        threshold: float = Query(
            DEFAULT_THRESHOLD, gt=0, description="Alert when quantity is below this value"
        ),
    ) -> dict:
        products = store.below(threshold)
        return {"threshold": threshold, "count": len(products), "products": products}

    @app.patch(
        "/inventory/{product_id}",
        response_model=Product,
        summary="Change the stock of a product by a delta",
        responses={
            400: {"description": "The change would leave negative stock"},
            404: {"description": "Product not found"},
        },
    )
    def update_stock(product_id: int, payload: StockChange) -> dict:
        try:
            return store.adjust(product_id, payload.delta)
        except ProductNotFound:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product {product_id} not found. Call GET /inventory to see valid ids.",
            )
        except InsufficientStock as exc:
            product = exc.product
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Not enough stock of '{product['name']}': there are {product['quantity']} "
                    f"{product['unit']}, cannot remove {abs(exc.delta)}."
                ),
            )

    return app


app = create_app()
