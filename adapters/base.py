#!/usr/bin/env python3
"""SaaS adapter contract for ARTGEN Video Studio.

Every backend that Video Studio can run against implements
:class:`VideoAdapter`.  Production uses ``artgen_bridge.py`` (Apps Script
Brain + Drive via the ARTGEN gateway); local/offline runs use
``local_adapter.py`` (plain filesystem under one root directory).

The adapter layer owns *transport only*.  Video modules keep their local
pipeline logic, style/library data, timing and critic behaviour; events and
artifacts leave the runner through one of these methods.

Workspace isolation
-------------------
Video artifacts never touch ``ARTGEN_OS/04_DATA_OUTPUTS``.  The seven
explicit ``video_*`` keys map 1:1 onto ``ARTGEN_VIDEO_OS/`` folders:

    video_references   -> 01_REFERENCES
    video_styles       -> 02_STYLES
    video_library      -> 03_LIBRARY
    video_checkpoints  -> 04_CHECKPOINTS
    video_previews     -> 05_PREVIEWS
    video_finals       -> 06_FINALS
    video_logs         -> 07_LOGS
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, Tuple

VIDEO_WORKSPACE_KEYS: Tuple[str, ...] = (
    "video_references",
    "video_styles",
    "video_library",
    "video_checkpoints",
    "video_previews",
    "video_finals",
    "video_logs",
)

WORKSPACE_FOLDERS: Dict[str, str] = {
    "video_references": "01_REFERENCES",
    "video_styles": "02_STYLES",
    "video_library": "03_LIBRARY",
    "video_checkpoints": "04_CHECKPOINTS",
    "video_previews": "05_PREVIEWS",
    "video_finals": "06_FINALS",
    "video_logs": "07_LOGS",
}

VIDEO_OS_NAME = "ARTGEN_VIDEO_OS"
VIDEO_LEDGER_NAME = "ARTGEN_Video_Ledger"


class AdapterError(RuntimeError):
    """Raised when an adapter is misconfigured or cannot complete a call."""


def workspace_folder(workspace: str) -> str:
    """Return the ARTGEN_VIDEO_OS folder for a video workspace key."""
    key = str(workspace or "").strip()
    if key not in WORKSPACE_FOLDERS:
        raise AdapterError("unknown video workspace: " + key)
    return WORKSPACE_FOLDERS[key]


class VideoAdapter(ABC):
    """Transport contract shared by the Brain bridge and local filesystem."""

    workspace_keys = VIDEO_WORKSPACE_KEYS

    # ---- artifacts -------------------------------------------------------
    @abstractmethod
    def upload_file(self, workspace: str, local_path: str, remote_name: str,
                    mime_type: str = "application/octet-stream",
                    task_id: str = "", run_id: str = "") -> Dict[str, Any]:
        """Upload one artifact into an explicit ``video_*`` workspace."""

    @abstractmethod
    def download_file(self, workspace: str, remote_name: str,
                      dest: str) -> Dict[str, Any]:
        """Download one artifact from an explicit ``video_*`` workspace."""

    @abstractmethod
    def upload_checkpoint(self, task_id: str, path: str,
                          remote_name: Optional[str] = None) -> Dict[str, Any]:
        """Store a ``ckpt_<task>.tar.gz`` checkpoint in ``video_checkpoints``."""

    @abstractmethod
    def upload_preview(self, task_id: str, path: str,
                       remote_name: Optional[str] = None) -> Dict[str, Any]:
        """Store a low-res storyboard preview in ``video_previews``."""

    @abstractmethod
    def upload_final(self, task_id: str, path: str,
                     remote_name: Optional[str] = None) -> Dict[str, Any]:
        """Store a verified final MP4 in ``video_finals``."""

    # ---- lifecycle / pipeline events ------------------------------------
    @abstractmethod
    def emit_stage(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST ``VIDEO_STAGE`` for pipeline progress/approval telemetry."""

    @abstractmethod
    def emit_task_result(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST the terminal ``TASK_RESULT`` (OK/FAILED/awaiting_approval)."""

    @abstractmethod
    def emit_log(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """POST ``VIDEO_LOG`` for stage diagnostics under ``07_LOGS``."""

    # ---- credit ledger / quota ------------------------------------------
    @abstractmethod
    def consume_credit(self, site_name: str, amount: int = 1) -> Dict[str, Any]:
        """Consume video credits; fail closed on backend errors."""

    @abstractmethod
    def quota_check(self, stage: str,
                    payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Check whether ``stage`` may spend visual-critic quota."""
