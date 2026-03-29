import asyncio
import os

from .observer import run_observer
from .saga_recovery import run_recovery


async def _main() -> None:
    db_path = os.getenv("DB_PATH", "./fractal.db")
    metadata_url = os.getenv("METADATA_URL", "http://localhost:8000")

    async def _recovery_loop() -> None:
        while True:
            try:
                await run_recovery(db_path, metadata_url)
            except Exception:
                pass
            await asyncio.sleep(120)

    asyncio.create_task(_recovery_loop())
    await run_observer(db_path, metadata_url, interval_s=60)


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
