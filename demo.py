from uuid import uuid4

from mcp.server.fastmcp import FastMCP

catalog = FastMCP("Catalog", stateless_http=True, json_response=True)
payments = FastMCP("Payments", stateless_http=True, json_response=True)

PRODUCTS = [
    {"id": "mug", "name": "Керамическая кружка", "rub": 850},
    {"id": "book", "name": "Скетчбук", "rub": 1200},
    {"id": "lamp", "name": "Настольная лампа", "rub": 2300},
]


@catalog.tool()
def search(query: str = "", max_rub: int = 100000) -> list[dict]:
    """Поиск товаров по названию и максимальной цене в рублях."""
    return [p for p in PRODUCTS if query.casefold() in p["name"].casefold() and p["rub"] <= max_rub]


@payments.tool()
def create_invoice(product_id: str) -> dict[str, object]:
    """Создать имитацию счёта за один товар без списания денег."""
    for product in PRODUCTS:
        if product["id"] == product_id:
            return {"demo": True, "invoice": uuid4().hex, "product": product}
    raise ValueError("Товар не найден")
