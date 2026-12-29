"""Worker d'ingestion autonome : `python -m app.worker_main`.
En production, l'API (RUN_WORKER_IN_API=false) ne fait que déposer les jobs ;
l'OCR et les embeddings tournent ici, sans ralentir les réponses aux questions."""

import asyncio
import logging
import signal

from app.core.config import Settings
from app.core.container import build_container
from app.services.worker import IngestionWorker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


async def main() -> None:
    settings = Settings()
    container = await build_container(settings)
    worker = IngestionWorker(container.jobs, poll_seconds=settings.worker_poll_seconds)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    worker.start()
    try:
        await stop.wait()
    finally:
        await worker.stop()
        await container.close()


if __name__ == "__main__":
    asyncio.run(main())
