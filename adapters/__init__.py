"""Video Studio SaaS adapters (Brain bridge + local filesystem)."""

from .base import (
    AdapterError,
    VIDEO_LEDGER_NAME,
    VIDEO_OS_NAME,
    VIDEO_WORKSPACE_KEYS,
    VideoAdapter,
    WORKSPACE_FOLDERS,
    workspace_folder,
)
from .artgen_bridge import ArtgenBridgeAdapter, mask_secret_text
from .local_adapter import LocalAdapter

__all__ = [
    "AdapterError",
    "ArtgenBridgeAdapter",
    "VIDEO_LEDGER_NAME",
    "VIDEO_OS_NAME",
    "VIDEO_WORKSPACE_KEYS",
    "VideoAdapter",
    "LocalAdapter",
    "WORKSPACE_FOLDERS",
    "mask_secret_text",
    "workspace_folder",
]


def get_adapter(mode: str = "", **kwargs):
    """Select ``bridge`` or ``local``; defaults to bridge when configured."""
    import os

    choice = str(mode or os.environ.get("VIDEO_ADAPTER") or "").strip().lower()
    if not choice:
        choice = "bridge" if os.environ.get("APPS_SCRIPT_URL") and os.environ.get("APPS_SCRIPT_TOKEN") else "local"
    if choice in ("bridge", "artgen", "artgen_bridge"):
        return ArtgenBridgeAdapter(**kwargs)
    if choice in ("local", "filesystem", "fs"):
        return LocalAdapter(**kwargs)
    raise AdapterError("unknown adapter mode: " + choice)
