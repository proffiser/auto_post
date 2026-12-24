"""Dedicated mail process; it never starts phone, publishing or render jobs."""

import asyncio
import signal
from app.services.mail_worker import serve


async def main():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    await serve(stop)


if __name__ == "__main__":
    asyncio.run(main())
