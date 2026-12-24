"""Запуск API для локальной разработки: python run.py

Нужен из-за Windows: psycopg в асинхронном режиме не работает на
ProactorEventLoop, который стоит по умолчанию, а uvicorn создаёт цикл событий
раньше, чем импортирует приложение — поэтому политику ставим здесь, до импорта.
В Docker (Linux) достаточно обычного `uvicorn app.main:app`.
"""

import asyncio
import os
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        reload=os.getenv("RELOAD", "1") == "1",
    )
