"""CSV-backed product storage for the inventory API.

products.csv is the single source of truth. Every change is written to a
temporary file first and then swapped in, so an interrupted write can never
leave a half-written catalog behind.
"""

from __future__ import annotations

import csv
import os
import tempfile
import threading
from pathlib import Path

FIELDS = ["id", "name", "quantity", "unit"]

# Starting catalog for Carla's coffee-shop supply store (used only when
# products.csv does not exist yet).
SEED_PRODUCTS = [
    ("Arabica coffee beans 1 kg", 24, "bags"),
    ("Robusta coffee beans 1 kg", 8, "bags"),
    ("Decaf coffee beans 1 kg", 6, "bags"),
    ("Oat milk", 18, "litres"),
    ("Whole milk", 40, "litres"),
    ("Almond milk", 9, "litres"),
    ("Paper cups 12 oz", 450, "units"),
    ("Cup lids 12 oz", 380, "units"),
    ("Vanilla syrup", 5, "bottles"),
    ("Caramel syrup", 12, "bottles"),
    ("Cane sugar", 15, "kg"),
    ("Paper filters", 3, "boxes"),
]


class ProductNotFound(Exception):
    pass


class DuplicateProduct(Exception):
    pass


class InsufficientStock(Exception):
    def __init__(self, product: dict, delta: float):
        self.product = product
        self.delta = delta
        super().__init__("insufficient stock")


def _number(value: float) -> int | float:
    """Keep whole numbers as int (24, not 24.0) and round decimals to 3 places."""
    value = round(float(value), 3)
    return int(value) if value.is_integer() else value


class ProductStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        if not self.path.exists():
            self._write(
                [
                    {"id": index, "name": name, "quantity": qty, "unit": unit}
                    for index, (name, qty, unit) in enumerate(SEED_PRODUCTS, start=1)
                ]
            )

    # -- file access -------------------------------------------------------
    def _read(self) -> list[dict]:
        with self.path.open(newline="", encoding="utf-8") as handle:
            return [
                {
                    "id": int(row["id"]),
                    "name": row["name"],
                    "quantity": _number(row["quantity"]),
                    "unit": row["unit"],
                }
                for row in csv.DictReader(handle)
            ]

    def _write(self, products: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".products-", suffix=".csv")
        try:
            with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(products)
            os.replace(tmp_name, self.path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    # -- operations ----------------------------------------------------------
    def list(self) -> list[dict]:
        with self._lock:
            return self._read()

    def add(self, name: str, quantity: float, unit: str) -> dict:
        with self._lock:
            products = self._read()
            if any(p["name"].casefold() == name.casefold() for p in products):
                raise DuplicateProduct(name)
            product = {
                "id": max((p["id"] for p in products), default=0) + 1,
                "name": name,
                "quantity": _number(quantity),
                "unit": unit,
            }
            products.append(product)
            self._write(products)
            return product

    def adjust(self, product_id: int, delta: float) -> dict:
        with self._lock:
            products = self._read()
            for product in products:
                if product["id"] == product_id:
                    new_quantity = _number(product["quantity"] + delta)
                    if new_quantity < 0:
                        raise InsufficientStock(product, delta)
                    product["quantity"] = new_quantity
                    self._write(products)
                    return product
            raise ProductNotFound(product_id)

    def below(self, threshold: float) -> list[dict]:
        return [p for p in self.list() if p["quantity"] < threshold]
