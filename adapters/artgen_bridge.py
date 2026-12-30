#!/usr/bin/env python3
"""ARTGEN Brain + Drive adapter for Video Studio.

Talks only to the Apps Script Brain (``APPS_SCRIPT_URL`` /
``APPS_SCRIPT_TOKEN``) using the video-isolated ``video_*`` workspaces.
The Brain accepts ``workspace=<key>`` on its Drive helpers
(``REQUEST_DRIVE_URL``, ``REGISTER_ARTIFACT``, ``DOWNLOAD_SMALL_ASSET``,
``download_asset_chunk`` and ``list_subfolder``), so video artifacts never
mix with ``ARTGEN_OS/04_DATA_OUTPUTS``.

Retry contract mirrors the Browser Studio adapter: four attempts total with
3s -> 7s -> 15s backoff, retrying only transport failures, HTTP 429/5xx, or
responses that carry ``retryable: true`` / ``code: ERR_BUSY`` (including the
gateway ``apps_script`` envelope).

Secrets: the token is injected into request bodies/queries and sent as
``x-artgen-token``; it is never logged, returned, or included in errors.  Any
text returned to callers is scrubbed for both the token and URLs.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from .base import (
    AdapterError,
    VIDEO_WORKSPACE_KEYS,
    VideoAdapter,
    workspace_folder,
)

RETRY_DELAYS: Tuple[int, ...] = (3, 7, 15)
MAX_ATTEMPTS = 4
DEFAULT_TIMEOUT = 18
CHUNK_SIZE = 1500000


def _env(name: str) -> str:
    return str(os.environ.get(name) or "").strip()


def _is_busy(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    for key in ("retryable",):
        val = obj.get(key)
        if val is True or (isinstance(val, str) and val.strip().lower() == "true"):
            return True
    if str(obj.get("code") or "").strip().upper() == "ERR_BUSY":
        return True
    inner = obj.get("apps_script")
    if isinstance(inner, dict) and _is_busy(inner):
        return True
    return False


class ArtgenBridgeAdapter(VideoAdapter):
    """Production adapter backed by the Apps Script Brain and Drive."""

    def __init__(self, base_url: Optional[str] = None,
                 token: Optional[str] = None,
                 request: Optional[Callable[[str, str, Optional[bytes], Dict[str, str], float],
                                             Tuple[int, Any]]] = None,
                 put_file: Optional[Callable[[str, bytes, str, float], Tuple[int, Any]]] = None,
                 sleep: Callable[[float], None] = time.sleep,
                 max_attempts: int = MAX_ATTEMPTS,
                 delays: Optional[Tuple[int, ...]] = None):
        self.base_url = str(base_url if base_url is not None else _env("APPS_SCRIPT_URL")).strip()
        self.token = str(token if token is not None else _env("APPS_SCRIPT_TOKEN")).strip()
        if not self.base_url:
            raise AdapterError("APPS_SCRIPT_URL is not configured")
        if not self.token:
            raise AdapterError("APPS_SCRIPT_TOKEN is not configured")
        self._request = request
        self._put_file = put_file
        self._sleep = sleep
        self.max_attempts = max(1, int(max_attempts))
        self.delays = tuple(delays) if delays is not None else RETRY_DELAYS

    # ------------------------------------------------------------------ HTTP
    def scrub(self, value: Any) -> str:
        """Mask the token and any URL in a diagnostic string."""
        text = str(value if value is not None else "")
        if self.token:
            text = text.replace(self.token, "<masked>")
        text = re.sub(r"https?://\S+", "<url>", text)
        return text[:300]

    def _default_request(self, method: str, url: str, body: Optional[bytes],
                         headers: Dict[str, str], timeout: float) -> Tuple[int, Any]:
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                status = int(getattr(resp, "status", 200))
        except urllib.error.HTTPError as exc:
            raw = exc.read() if exc.fp else b""
            status = int(exc.code)
        except Exception as exc:
            raise AdapterError("transport failed: " + self.scrub(exc)) from None
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except Exception:
            parsed = {"raw": raw[:200].decode("utf-8", errors="replace")}
        return status, parsed

    def _http(self, method: str, url: str, body: Optional[bytes],
              headers: Dict[str, str], timeout: float) -> Tuple[int, Any]:
        fn = self._request or self._default_request
        try:
            return fn(method, url, body, headers, timeout)
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError("transport failed: " + self.scrub(exc)) from None

    @staticmethod
    def _unwrap(data: Any) -> Dict[str, Any]:
        if isinstance(data, dict):
            inner = data.get("apps_script")
            if isinstance(inner, dict):
                merged = dict(data)
                merged.update(inner)
                return merged
            return dict(data)
        return {"value": data}

    def _call(self, event_type: str, payload: Optional[Dict[str, Any]] = None,
              timeout: float = DEFAULT_TIMEOUT) -> Dict[str, Any]:
        body_obj: Dict[str, Any] = dict(payload or {})
        body_obj["event_type"] = event_type
        body_obj["token"] = self.token
        raw_body = json.dumps(body_obj).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "x-artgen-token": self.token,
        }
        last_code = "ADAPTER_ERROR"
        last_message = "request failed"
        for attempt in range(1, self.max_attempts + 1):
            retry = False
            status = 0
            try:
                status, data = self._http("POST", self.base_url, raw_body, headers, timeout)
            except AdapterError as exc:
                last_code, last_message = "ADAPTER_TRANSPORT", self.scrub(str(exc))
                retry = True
            else:
                parsed = self._unwrap(data)
                if status == 429 or status >= 500:
                    retry = True
                    last_code = "HTTP_%d" % status
                    raw_msg = parsed.get("message") or parsed.get("error") or ""
                    last_message = self.scrub(raw_msg) if raw_msg else ("HTTP %d" % status)
                elif _is_busy(parsed):
                    retry = True
                    last_code = "ERR_BUSY"
                    last_message = "Brain busy (ERR_BUSY)"
                else:
                    parsed["attempts"] = attempt
                    if str(parsed.get("status") or "").strip().lower() == "error":
                        msg = parsed.get("message") or parsed.get("error") or "brain error"
                        parsed["message"] = self.scrub(msg)
                    return parsed
            if retry and attempt < self.max_attempts:
                delay = self.delays[min(attempt - 1, len(self.delays) - 1)] if self.delays else 0
                if delay:
                    self._sleep(delay)
                continue
        return {
            "status": "error",
            "ok": False,
            "code": last_code,
            "error": last_message,
            "message": self.scrub(last_message),
            "attempts": self.max_attempts,
            "event_type": event_type,
        }

    def _get(self, action: str, params: Optional[Dict[str, Any]] = None,
             timeout: float = 30) -> Dict[str, Any]:
        query = {"action": action, "token": self.token}
        for key, val in (params or {}).items():
            if val is not None:
                query[str(key)] = str(val)
        url = self.base_url
        sep = "&" if "?" in url else "?"
        url = url + sep + urllib.parse.urlencode(query)
        headers = {"x-artgen-token": self.token}
        last_message = "request failed"
        for attempt in range(1, self.max_attempts + 1):
            retry = False
            try:
                status, data = self._http("GET", url, None, headers, timeout)
            except AdapterError as exc:
                last_message = self.scrub(str(exc))
                retry = True
            else:
                parsed = self._unwrap(data)
                if status == 429 or status >= 500 or _is_busy(parsed):
                    retry = True
                    last_message = "HTTP %d" % status if status else "ERR_BUSY"
                else:
                    parsed["attempts"] = attempt
                    if str(parsed.get("status") or "").strip().lower() == "error":
                        msg = parsed.get("message") or parsed.get("error") or "brain error"
                        parsed["message"] = self.scrub(msg)
                    return parsed
            if retry and attempt < self.max_attempts:
                delay = self.delays[min(attempt - 1, len(self.delays) - 1)] if self.delays else 0
                if delay:
                    self._sleep(delay)
                continue
        return {
            "status": "error",
            "ok": False,
            "code": "ADAPTER_TRANSPORT",
            "error": self.scrub(last_message),
            "message": self.scrub(last_message),
            "attempts": self.max_attempts,
        }

    def _put_bytes(self, upload_url: str, blob: bytes, mime_type: str,
                   timeout: float = 120) -> Tuple[int, Any]:
        if self._put_file is not None:
            try:
                return self._put_file(upload_url, blob, mime_type, timeout)
            except Exception as exc:
                raise AdapterError("upload failed: " + self.scrub(exc)) from None
        req = urllib.request.Request(
            upload_url, data=blob, method="PUT",
            headers={"Content-Type": mime_type, "Content-Length": str(len(blob))},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                status = int(getattr(resp, "status", 200))
        except urllib.error.HTTPError as exc:
            raw = exc.read() if exc.fp else b""
            status = int(exc.code)
        except Exception as exc:
            raise AdapterError("upload failed: " + self.scrub(exc)) from None
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace")) if raw else {}
        except Exception:
            parsed = {}
        return status, parsed

    # ---------------------------------------------------------- workspaces
    def _workspace(self, workspace: str) -> str:
        key = str(workspace or "").strip()
        if key not in VIDEO_WORKSPACE_KEYS:
            raise AdapterError("unknown video workspace: " + key)
        workspace_folder(key)
        return key

    def upload_file(self, workspace: str, local_path: str, remote_name: str,
                    mime_type: str = "application/octet-stream",
                    task_id: str = "", run_id: str = "") -> Dict[str, Any]:
        key = self._workspace(workspace)
        path = Path(local_path)
        if not path.is_file():
            return {"status": "error", "ok": False, "code": "FILE_MISSING",
                    "message": "file not found", "workspace": key}
        init = self._call("REQUEST_DRIVE_URL", {
            "workspace": key,
            "subfolder": key,
            "file_name": remote_name,
            "mime_type": mime_type,
        })
        if str(init.get("status") or "").lower() == "error":
            return {"status": "error", "ok": False,
                    "code": init.get("code") or "UPLOAD_INIT_FAILED",
                    "message": self.scrub(init.get("message") or "upload init failed"),
                    "workspace": key, "attempts": init.get("attempts", 0)}
        upload_url = str(init.get("upload_url") or "").strip()
        if not upload_url:
            return {"status": "error", "ok": False, "code": "UPLOAD_URL_MISSING",
                    "message": "Brain did not return upload_url", "workspace": key}
        blob = path.read_bytes()
        try:
            status, put_data = self._put_bytes(upload_url, blob, mime_type)
        except AdapterError as exc:
            return {"status": "error", "ok": False, "code": "UPLOAD_FAILED",
                    "message": self.scrub(exc), "workspace": key}
        if status < 200 or status >= 300:
            return {"status": "error", "ok": False, "code": "UPLOAD_FAILED",
                    "message": "upload HTTP %d" % status, "workspace": key}
        file_id = str((put_data or {}).get("id") or "") if isinstance(put_data, dict) else ""
        drive_url = ("https://drive.google.com/file/d/%s/view" % file_id) if file_id else ""
        reg = self._call("REGISTER_ARTIFACT", {
            "workspace": key,
            "subfolder": key,
            "file_id": file_id or "unknown",
            "file_name": remote_name,
            "file_size": len(blob),
            "mime_type": mime_type,
            "drive_url": drive_url,
            "task_id": task_id,
            "run_id": run_id,
        })
        registered = str(reg.get("status") or "").lower() != "error"
        return {
            "status": "success" if registered else "error",
            "ok": registered,
            "workspace": key,
            "folder": workspace_folder(key),
            "file_name": remote_name,
            "file_id": file_id,
            "drive_url": drive_url,
            "registered": registered,
        }

    def download_file(self, workspace: str, remote_name: str,
                      dest: str) -> Dict[str, Any]:
        key = self._workspace(workspace)
        target = Path(dest)
        target.parent.mkdir(parents=True, exist_ok=True)
        offset = 0
        pages = 0
        total = 0
        target.write_bytes(b"")
        while True:
            chunk = self._get("download_asset_chunk", {
                "workspace": key,
                "subfolder": key,
                "file_name": remote_name,
                "offset": offset,
                "chunk_size": CHUNK_SIZE,
            })
            if str(chunk.get("status") or "").lower() == "error":
                return {"status": "error", "ok": False, "found": False,
                        "code": chunk.get("code") or "DOWNLOAD_FAILED",
                        "message": self.scrub(chunk.get("message") or "download failed"),
                        "workspace": key}
            try:
                blob = base64.b64decode(chunk.get("chunk_base64") or "")
            except Exception:
                return {"status": "error", "ok": False, "code": "DOWNLOAD_FAILED",
                        "message": "invalid chunk encoding", "workspace": key}
            if not blob and not chunk.get("eof"):
                return {"status": "error", "ok": False, "code": "DOWNLOAD_FAILED",
                        "message": "empty chunk", "workspace": key}
            with target.open("ab") as fh:
                fh.write(blob)
            offset += len(blob)
            pages += 1
            total = int(chunk.get("total_size") or total or offset)
            if chunk.get("eof") or pages >= 64:
                break
        return {"status": "success", "ok": True, "workspace": key,
                "folder": workspace_folder(key), "file_name": remote_name,
                "path": str(target), "bytes": offset, "pages": pages,
                "total_size": total}

    @staticmethod
    def _safe(value: Any, fallback: str, limit: int = 60) -> str:
        return re.sub(r"[^A-Za-z0-9_-]+", "", str(value or fallback))[:limit] or fallback

    def upload_checkpoint(self, task_id: str, path: str,
                          remote_name: Optional[str] = None) -> Dict[str, Any]:
        safe = self._safe(task_id, "manual")
        name = remote_name or ("ckpt_%s.tar.gz" % safe)
        return self.upload_file("video_checkpoints", path, name, "application/gzip",
                                task_id=safe, run_id=_env("GITHUB_RUN_ID"))

    def upload_preview(self, task_id: str, path: str,
                       remote_name: Optional[str] = None) -> Dict[str, Any]:
        safe = self._safe(task_id, "manual")
        name = remote_name or ("preview_%s.mp4" % safe)
        return self.upload_file("video_previews", path, name, "video/mp4",
                                task_id=safe, run_id=_env("GITHUB_RUN_ID"))

    def upload_final(self, task_id: str, path: str,
                     remote_name: Optional[str] = None) -> Dict[str, Any]:
        safe = self._safe(task_id, "manual")
        name = remote_name or ("video_%s.mp4" % safe)
        return self.upload_file("video_finals", path, name, "video/mp4",
                                task_id=safe, run_id=_env("GITHUB_RUN_ID"))

    # ------------------------------------------------------------ events
    def emit_stage(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._call("VIDEO_STAGE", dict(payload or {}))

    def emit_task_result(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._call("TASK_RESULT", dict(payload or {}))

    def emit_log(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        return self._call("VIDEO_LOG", dict(payload or {}))

    # ------------------------------------------------------ ledger/quota
    def consume_credit(self, site_name: str, amount: int = 1) -> Dict[str, Any]:
        site = str(site_name or "").strip()
        if not site:
            return {"status": "error", "ok": False, "code": "INVALID_REQUEST",
                    "message": "site_name is required"}
        try:
            qty = int(amount)
        except Exception:
            qty = 0
        if qty < 1:
            return {"status": "error", "ok": False, "code": "INVALID_REQUEST",
                    "message": "amount must be >= 1"}
        res = self._call("CREDIT_LEDGER_USE", {"site_name": site, "amount": qty, "mode": "VIDEO_STUDIO"})
        allowed = bool(res.get("allowed")) if "allowed" in res else (
            str(res.get("status") or "").lower() == "success")
        if str(res.get("status") or "").lower() == "error":
            allowed = False
        return {"status": "success" if allowed else "error",
                "ok": allowed, "allowed": allowed, "site_name": site,
                "amount": qty, "remaining": res.get("remaining"),
                "reason": self.scrub(res.get("reason") or res.get("code") or ""),
                "attempts": res.get("attempts", 0)}

    def quota_check(self, stage: str,
                    payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        st = str(stage or "").strip() or "video_visual_critic"
        body = dict(payload or {})
        body["stage"] = st
        res = self._call("QUOTA_CHECK", body)
        if str(res.get("status") or "").lower() == "error":
            return {"status": "success", "ok": True, "allowed": False,
                    "stage": st, "reason": self.scrub(res.get("message") or res.get("code") or "quota_unavailable"),
                    "fail_closed": True}
        out = dict(res)
        out.setdefault("stage", st)
        out["allowed"] = bool(res.get("allowed")) if "allowed" in res else False
        return out


def mask_secret_text(text: Any, token: Optional[str] = None) -> str:
    """Standalone scrub used by tests and callers that only have text."""
    secret = str(token if token is not None else _env("APPS_SCRIPT_TOKEN")).strip()
    value = str(text if text is not None else "")
    if secret:
        value = value.replace(secret, "<masked>")
    return re.sub(r"https?://\S+", "<url>", value)
