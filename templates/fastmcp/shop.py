# /// script
# requires-python = ">=3.12"
# dependencies = ["fastmcp==3.4.16"]
# ///
"""Учебный магазин. Запуск из корня проекта: uv run templates/fastmcp/shop.py"""

import argparse
import asyncio
import os
from uuid import uuid4

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError


def demo_server() -> FastMCP:
    # Автономный режим. Имена совпадают с инструментами демосерверов хаба.
    server = FastMCP("Учебный магазин")
    products = [
        {"id": "mug", "name": "Керамическая кружка", "rub": 850},
        {"id": "book", "name": "Скетчбук", "rub": 1200},
        {"id": "lamp", "name": "Настольная лампа", "rub": 2300},
    ]

    # Декоратор публикует функцию как MCP-инструмент.
    # Из аннотаций FastMCP строит схему аргументов для клиента.
    @server.tool
    def catalog__search(query: str = "", max_rub: int = 100000) -> list[dict]:
        """Найти товары по названию и бюджету."""
        return [
            item for item in products
            if query.casefold() in item["name"].casefold() and item["rub"] <= max_rub
        ]

    @server.tool
    def payments__create_invoice(product_id: str) -> dict[str, object]:
        """Сформировать тестовый счёт без списания денег."""
        for item in products:
            if item["id"] == product_id:
                return {"demo": True, "invoice": uuid4().hex, "product": item}
        raise ToolError("Товар не найден")

    return server


def make_client(use_hub: bool) -> Client:
    if not use_hub:
        # Клиент и сервер общаются в памяти одного процесса.
        return Client(demo_server())

    # В HTTP-режиме FastMCP сам добавит Bearer и будет передавать ID сессии.
    key = os.getenv("MCP_HUB_KEY")
    if not key:
        raise SystemExit("Для --hub задайте MCP_HUB_KEY в окружении клиента.")
    url = os.getenv("MCP_HUB_URL", "http://127.0.0.1:8000/mcp")
    return Client(url, auth=key)


async def search(client: Client, query: str = "", budget: int = 100000) -> list[dict]:
    response = await client.call_tool(
        "catalog__search", {"query": query, "max_rub": budget}
    )
    # Оба демосервера возвращают список внутри поля result.
    return response.structured_content["result"]


async def main(use_hub: bool):
    # Вход в контекст выполняет initialize. Выход закрывает сессию даже при ошибке.
    async with make_client(use_hub) as client:
        print("1. Проверяем связь и узнаём доступные инструменты")
        if not await client.ping():
            raise RuntimeError("Сервер не ответил на ping")
        tools = await client.list_tools()
        for tool in tools:
            print(tool.name, list(tool.inputSchema.get("properties", {})))
        required = {"catalog__search", "payments__create_invoice"}
        missing = required.difference(tool.name for tool in tools)
        if missing:
            raise SystemExit("Включите серверы и выдайте доступ к " + ", ".join(sorted(missing)))

        print("2. Ищем подарок до 1500 ₽ и разбираем структурированный ответ")
        products = await search(client, budget=1500)
        for product in products:
            print(product["name"], product["rub"], "₽")

        print("3. Параллельно запрашиваем две категории в одной сессии")
        mugs, lamps = await asyncio.gather(search(client, "кружка"), search(client, "лампа"))
        print("Кружки", mugs)
        print("Лампы", lamps)

        print("4. Обрабатываем ошибку инструмента и продолжаем работу")
        # По умолчанию FastMCP возбуждает ToolError. Здесь проверяем результат вручную.
        failed = await client.call_tool(
            "payments__create_invoice", {"product_id": "missing"}, raise_on_error=False
        )
        if not failed.is_error:
            raise RuntimeError("Ожидалась ошибка для отсутствующего товара")
        print(failed.content[0].text)

        print("5. Передаём результат поиска второму инструменту")
        if not products:
            print("Нет подходящих товаров. Счёт не создаём.")
            return
        cheapest = min(products, key=lambda item: item["rub"])
        response = await client.call_tool(
            "payments__create_invoice", {"product_id": cheapest["id"]}
        )
        invoice = response.structured_content
        print("Тестовый счёт", invoice["invoice"], invoice["product"]["name"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hub", action="store_true", help="Подключиться к демосерверам MCP Hub")
    asyncio.run(main(parser.parse_args().hub))
