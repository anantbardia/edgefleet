"""Clear all firmware releases and deployment jobs for a fresh live demo."""

import asyncio
import os
import sys
from pathlib import Path

project_root = Path(__file__).resolve().parent.parent
os.chdir(str(project_root))

backend_path = project_root / "backend"
sys.path.insert(0, str(backend_path))

from sqlalchemy import delete
from app.config import settings
from app.database.session import async_session_factory, close_db, init_db
from app.models.deployment import DeploymentAudit, DeploymentJob
from app.models.firmware import FirmwareRelease


async def clear_releases():
    await init_db()
    async with async_session_factory() as db:
        print("Clearing deployment audits...")
        await db.execute(delete(DeploymentAudit))
        print("Clearing deployment jobs...")
        await db.execute(delete(DeploymentJob))
        print("Clearing firmware releases...")
        await db.execute(delete(FirmwareRelease))
        await db.commit()

    storage_dir = Path(settings.FIRMWARE_STORAGE_PATH)
    if storage_dir.exists():
        for f in storage_dir.iterdir():
            if f.is_file():
                try:
                    f.unlink()
                except Exception:
                    pass

    print("[✓] All firmware releases cleared! Dashboard registry is now a clean slate for live demo.")
    await close_db()


if __name__ == "__main__":
    asyncio.run(clear_releases())
