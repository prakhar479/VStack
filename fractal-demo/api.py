from __future__ import annotations

import asyncio
from typing import Any

from manager import ComposeCommandError, ManagerError, SystemManager, managed_system


def create_manager(**kwargs: Any) -> SystemManager:
    """Create a SystemManager with passthrough keyword arguments."""
    return SystemManager(**kwargs)


def get_metadata_app() -> Any:
    from metadata.main import app

    return app


def get_dashboard_app() -> Any:
    from dashboard.main import app

    return app


async def run_client_async(video_id: str, metadata_url: str) -> None:
    from client.main import run_client as _run_client

    await _run_client(video_id, metadata_url)


def run_client(video_id: str, metadata_url: str) -> None:
    asyncio.run(run_client_async(video_id, metadata_url))


def upload_video(source_path: str, video_id: str, metadata_url: str) -> None:
    from uploader.main import upload_video as _upload_video

    _upload_video(source_path, video_id, metadata_url)


__all__ = [
    "ComposeCommandError",
    "ManagerError",
    "SystemManager",
    "managed_system",
    "create_manager",
    "get_metadata_app",
    "get_dashboard_app",
    "run_client",
    "run_client_async",
    "upload_video",
]
