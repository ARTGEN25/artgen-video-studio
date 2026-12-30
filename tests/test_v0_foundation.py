#!/usr/bin/env python3
"""Deterministic V0 foundation tests for ARTGEN Video Studio.

Covers:
  1. Adapter contract + 7 isolated video_* workspaces.
  2. C++ engine build + ffmpeg render + ffprobe verification (1s MP4).
  3. Local adapter artifacts/events/ledger/quota.
  4. Bridge adapter ERR_BUSY retry (3/7/15s), token/URL masking, chunked I/O.
  5. get_adapter selection and local pipeline smoke (when ffmpeg exists).

Loopback only for the mock Brain; no real tokens, Drive or network calls.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

import adapters  # noqa: E402
from adapters.base import (  # noqa: E402
    VIDEO_WORKSPACE_KEYS,
    VideoAdapter,
    WORKSPACE_FOLDERS,
)
from adapters.artgen_bridge import ArtgenBridgeAdapter  # noqa: E402
from adapters.local_adapter import LocalAdapter  # noqa: E402

FAKE_TOKEN = "secret-video-token-12345"
FAKE_URL = "https://script.example.invalid/exec"


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _has_tool(name):
    return bool(shutil.which(name))


class _MockBrain:
    def __init__(self):
        self.events = []
        self.busy_left = {}
        self.upload_blob = b""
        self.registered = []
        self.includes_secret = False
        self.server = None
        self.thread = None
        self.port = 0
        self.base = ""

    def start(self):
        self.port = _free_port()
        self.base = "http://127.0.0.1:%d" % self.port
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, obj):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception:
                    data = {}
                token = self.headers.get("x-artgen-token") or ""
                ev = str(data.get("event_type") or "")
                outer.events.append({"event": ev, "data": data, "token_header": token})
                left = outer.busy_left.get(ev, 0)
                if left > 0:
                    outer.busy_left[ev] = left - 1
                    return self._send(200, {
                        "status": "forwarded",
                        "ok": False,
                        "apps_script": {"status": "error", "code": "ERR_BUSY",
                                        "retryable": True, "message": "Busy"},
                    })
                if ev == "REQUEST_DRIVE_URL":
                    return self._send(200, {
                        "status": "success",
                        "apps_script": {
                            "status": "success",
                            "upload_url": outer.base + "/upload/file-up-1",
                            "folder_id": "video-folder-1",
                            "workspace": data.get("workspace"),
                        },
                    })
                if ev == "REGISTER_ARTIFACT":
                    outer.registered.append(data)
                    return self._send(200, {
                        "status": "success",
                        "apps_script": {"status": "success", "registered": True,
                                        "file_id": data.get("file_id")},
                    })
                if ev == "VIDEO_LOG" and outer.includes_secret:
                    return self._send(500, {
                        "status": "error",
                        "message": "failed posting to %s with token %s" % (FAKE_URL, FAKE_TOKEN),
                        "token": FAKE_TOKEN,
                    })
                return self._send(200, {
                    "status": "success",
                    "apps_script": {"status": "success", "event": ev,
                                    "allowed": data.get("allowed", True)},
                })

            def do_GET(self):
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                action = (qs.get("action") or [""])[0]
                outer.events.append({"event": action, "query": qs})
                if action == "download_asset_chunk":
                    offset = int((qs.get("offset") or ["0"])[0])
                    blob = outer.upload_blob
                    chunk = blob[offset:offset + 4]
                    return self._send(200, {
                        "status": "success",
                        "apps_script": {
                            "status": "success",
                            "chunk_base64": base64.b64encode(chunk).decode(),
                            "eof": bool(offset + len(chunk) >= len(blob)),
                            "total_size": len(blob),
                        },
                    })
                return self._send(200, {"status": "success"})

            def do_PUT(self):
                length = int(self.headers.get("Content-Length") or 0)
                outer.upload_blob = self.rfile.read(length) if length else b""
                return self._send(200, {"id": "file-up-1", "name": "uploaded"})

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()


def test_contract_and_workspaces():
    required = {
        "upload_file", "download_file", "upload_checkpoint",
        "upload_preview", "upload_final", "emit_stage",
        "emit_task_result", "emit_log", "consume_credit", "quota_check",
    }
    assert required.issubset(set(VideoAdapter.__abstractmethods__)), sorted(
        VideoAdapter.__abstractmethods__)
    assert len(VIDEO_WORKSPACE_KEYS) == 7, VIDEO_WORKSPACE_KEYS
    assert all(k.startswith("video_") for k in VIDEO_WORKSPACE_KEYS)
    assert set(VIDEO_WORKSPACE_KEYS) == set(WORKSPACE_FOLDERS)
    assert WORKSPACE_FOLDERS == {
        "video_references": "01_REFERENCES",
        "video_styles": "02_STYLES",
        "video_library": "03_LIBRARY",
        "video_checkpoints": "04_CHECKPOINTS",
        "video_previews": "05_PREVIEWS",
        "video_finals": "06_FINALS",
        "video_logs": "07_LOGS",
    }
    for cls in (ArtgenBridgeAdapter, LocalAdapter):
        for name in required:
            assert callable(getattr(cls, name, None)), (cls.__name__, name)
        assert not getattr(cls, "__abstractmethods__", set()), cls
    print("PASS contract_and_workspaces")


def test_cpp_engine_build_and_ffprobe():
    build = subprocess.run(["make", "-C", str(ROOT / "cpp_engine")],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stdout + build.stderr
    binary = ROOT / "cpp_engine" / "bin" / "video_probe"
    assert binary.is_file(), "video_probe binary missing"
    assert os.access(binary, os.X_OK), "video_probe not executable"

    if not (_has_tool("ffmpeg") and _has_tool("ffprobe")):
        print("SKIP cpp_engine render+ffprobe (ffmpeg/ffprobe not installed)")
        return

    tmp = Path(tempfile.mkdtemp(prefix="video_probe_"))
    try:
        out = tmp / "probe.mp4"
        render = subprocess.run([
            str(binary), "--out", str(out), "--width", "180", "--height",
            "320", "--fps", "30", "--seconds", "1",
        ], capture_output=True, text=True)
        assert render.returncode == 0, render.stdout + render.stderr
        assert "PROBE_OK" in render.stdout, render.stdout
        assert out.is_file() and out.stat().st_size > 0

        probe = subprocess.run([
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(out),
        ], capture_output=True, text=True)
        assert probe.returncode == 0, probe.stderr
        info = json.loads(probe.stdout)
        duration = float((info.get("format") or {}).get("duration") or 0)
        assert 0.8 <= duration <= 1.3, duration
        video = [s for s in info.get("streams", [])
                 if s.get("codec_type") == "video"]
        assert len(video) == 1, info.get("streams")
        assert video[0].get("codec_name") == "h264", video[0]
        assert int(video[0].get("width")) == 180, video[0]
        assert int(video[0].get("height")) == 320, video[0]
        print("PASS cpp_engine_build_and_ffprobe duration=%.2fs" % duration)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_local_adapter():
    tmp = Path(tempfile.mkdtemp(prefix="video_local_"))
    saved = os.environ.get("VIDEO_QUOTA_DEFAULT_CAP")
    os.environ["VIDEO_QUOTA_DEFAULT_CAP"] = "1"
    try:
        adapter = LocalAdapter(root=str(tmp))
        for folder in WORKSPACE_FOLDERS.values():
            assert (tmp / folder).is_dir(), folder

        sample = tmp / "sample.mp4"
        sample.write_bytes(b"video-bytes")
        for workspace in VIDEO_WORKSPACE_KEYS:
            up = adapter.upload_file(workspace, str(sample), "clip.mp4")
            assert up["status"] == "success" and up["ok"] is True, up
            assert up["workspace"] == workspace, up
            assert up["folder"] == WORKSPACE_FOLDERS[workspace], up
            assert (tmp / WORKSPACE_FOLDERS[workspace] / "clip.mp4").is_file()
            dest = tmp / "restore" / workspace / "clip.mp4"
            dl = adapter.download_file(workspace, "clip.mp4", str(dest))
            assert dl["found"] is True and dest.read_bytes() == b"video-bytes", dl

        ckpt_file = tmp / "ckpt_T1.tar.gz"
        ckpt_file.write_bytes(b"ckpt")
        ck = adapter.upload_checkpoint("T1", str(ckpt_file))
        assert ck["workspace"] == "video_checkpoints", ck
        assert (tmp / "04_CHECKPOINTS" / "ckpt_T1.tar.gz").is_file()
        up = adapter.upload_preview("T1", str(sample))
        assert up["workspace"] == "video_previews", up
        assert (tmp / "05_PREVIEWS" / "preview_T1.mp4").is_file()
        up = adapter.upload_final("T1", str(sample))
        assert up["workspace"] == "video_finals", up
        assert (tmp / "06_FINALS" / "video_T1.mp4").is_file()

        for fn, args in (
            (adapter.emit_stage, ({"task_id": "T1", "stage": "edit_only"},)),
            (adapter.emit_log, ({"task_id": "T1", "note": "probe"},)),
            (adapter.emit_task_result, ({"task_id": "T1", "status": "OK"},)),
        ):
            res = fn(*args)
            assert res["status"] == "success" and res["ok"] is True, res
        lines = (tmp / "07_LOGS" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        assert [json.loads(line)["event_type"] for line in lines] == [
            "VIDEO_STAGE", "VIDEO_LOG", "TASK_RESULT",
        ]

        ledger = {"sites": [{"site_name": "site-a", "quota_limit": 2,
                             "quota_used": 0, "status": "AVAILABLE"}]}
        (tmp / "credit_ledger.json").write_text(json.dumps(ledger), encoding="utf-8")
        ok = adapter.consume_credit("site-a", 1)
        assert ok["allowed"] is True and ok["remaining"] == 1, ok
        denied = adapter.consume_credit("unknown", 1)
        assert denied["allowed"] is False, denied
        q1 = adapter.quota_check("video_visual_critic")
        assert q1["allowed"] is True, q1
        q2 = adapter.quota_check("video_visual_critic")
        assert q2["allowed"] is False and q2["reason"] == "STRONG_QUOTA_EXCEEDED", q2
    finally:
        if saved is None:
            os.environ.pop("VIDEO_QUOTA_DEFAULT_CAP", None)
        else:
            os.environ["VIDEO_QUOTA_DEFAULT_CAP"] = saved
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS local_adapter")


def test_bridge_retry_and_masking():
    mock = _MockBrain()
    mock.start()
    sleeps = []
    try:
        adapter = ArtgenBridgeAdapter(
            base_url=mock.base, token=FAKE_TOKEN,
            sleep=lambda s: sleeps.append(s),
        )
        # 3x ERR_BUSY envelope then success on attempt 4 (delays 3,7,15).
        mock.busy_left["VIDEO_STAGE"] = 3
        res = adapter.emit_stage({"task_id": "T1", "stage": "edit_only"})
        assert res["status"] == "success", res
        assert res["attempts"] == 4, res
        assert sleeps == [3, 7, 15], sleeps
        assert len([e for e in mock.events if e["event"] == "VIDEO_STAGE"]) == 4
        assert all(e["token_header"] == FAKE_TOKEN for e in mock.events)
        assert FAKE_TOKEN not in json.dumps(res)

        # Exhausted retries return a scrubbed error envelope after 4 attempts.
        sleeps.clear()
        mock.busy_left["TASK_RESULT"] = 10
        res2 = adapter.emit_task_result({"task_id": "T1", "status": "OK"})
        assert res2["status"] == "error" and res2["code"] == "ERR_BUSY", res2
        assert res2["attempts"] == 4, res2
        assert sleeps == [3, 7, 15], sleeps

        # Fatal HTTP 500 is retried to the cap and scrubbed of URL + token.
        mock.includes_secret = True
        sleeps.clear()
        res3 = adapter.emit_log({"task_id": "T1"})
        assert res3["status"] == "error", res3
        blob = json.dumps(res3)
        assert FAKE_TOKEN not in blob and "http" not in blob, blob
        assert "<masked>" in blob and "<url>" in blob, blob
        assert sleeps == [3, 7, 15], sleeps
    finally:
        mock.stop()
    print("PASS bridge_retry_and_masking")


def test_bridge_upload_download_and_quota():
    mock = _MockBrain()
    mock.start()
    tmp = Path(tempfile.mkdtemp(prefix="video_bridge_"))
    try:
        adapter = ArtgenBridgeAdapter(base_url=mock.base, token=FAKE_TOKEN,
                                      sleep=lambda _s: None)
        preview = tmp / "preview_T1.mp4"
        preview.write_bytes(b"preview-video-bytes")
        up = adapter.upload_preview("T1", str(preview))
        assert up["status"] == "success" and up["ok"] is True, up
        assert up["workspace"] == "video_previews", up
        assert up["file_name"] == "preview_T1.mp4", up
        assert up["file_id"] == "file-up-1", up
        assert mock.upload_blob == b"preview-video-bytes"
        assert FAKE_TOKEN not in json.dumps(up)
        req = next(e for e in mock.events if e["event"] == "REQUEST_DRIVE_URL")
        assert req["data"]["workspace"] == "video_previews", req
        assert req["data"]["file_name"] == "preview_T1.mp4", req
        assert mock.registered and mock.registered[0]["workspace"] == "video_previews"
        assert mock.registered[0]["file_id"] == "file-up-1"
        assert mock.registered[0]["token"] == FAKE_TOKEN

        # Checkpoint/final route to their isolated workspaces.
        ckpt = tmp / "ckpt_T1.tar.gz"
        ckpt.write_bytes(b"ckpt-bytes")
        ck = adapter.upload_checkpoint("T1", str(ckpt))
        assert ck["workspace"] == "video_checkpoints" and ck["file_name"] == "ckpt_T1.tar.gz", ck
        final = tmp / "final.mp4"
        final.write_bytes(b"final-bytes")
        fin = adapter.upload_final("T1", str(final))
        assert fin["workspace"] == "video_finals" and fin["file_name"] == "video_T1.mp4", fin

        # Download uses chunked GET on the video workspace.
        mock.upload_blob = b"preview-video-bytes"
        dest = tmp / "restored" / "preview.mp4"
        dl = adapter.download_file("video_previews", "preview_T1.mp4", str(dest))
        assert dl["status"] == "success" and dl["bytes"] == len(mock.upload_blob), dl
        assert dest.read_bytes() == mock.upload_blob
        chunk_calls = [e for e in mock.events if e["event"] == "download_asset_chunk"]
        assert len(chunk_calls) >= 2
        assert chunk_calls[0]["query"]["workspace"] == ["video_previews"]
        assert FAKE_TOKEN not in json.dumps(dl)

        # Credit consumption + quota check forward expected events.
        cr = adapter.consume_credit("video-site", 2)
        assert cr["status"] == "success" and cr["allowed"] is True, cr
        qc = adapter.quota_check("video_visual_critic", {"task_id": "T1"})
        assert qc["status"] == "success" and qc["allowed"] is True, qc
        assert qc["stage"] == "video_visual_critic", qc
        events = [e["event"] for e in mock.events]
        assert "CREDIT_LEDGER_USE" in events and "QUOTA_CHECK" in events

        # Invalid workspace fails fast without HTTP.
        try:
            adapter.upload_file("browser_logs", str(preview), "x.mp4")
            raise AssertionError("invalid workspace must raise")
        except adapters.AdapterError:
            pass
    finally:
        mock.stop()
        shutil.rmtree(tmp, ignore_errors=True)
    print("PASS bridge_upload_download_and_quota")


def test_get_adapter_and_pipeline_smoke():
    root = tempfile.mkdtemp(prefix="video_select_")
    local = adapters.get_adapter("local", root=root)
    assert isinstance(local, LocalAdapter)
    shutil.rmtree(root, ignore_errors=True)

    saved_url = os.environ.pop("APPS_SCRIPT_URL", None)
    saved_tok = os.environ.pop("APPS_SCRIPT_TOKEN", None)
    try:
        try:
            adapters.get_adapter("bridge")
        except adapters.AdapterError:
            pass
        else:
            raise AssertionError("bridge without env must fail")
    finally:
        if saved_url is not None:
            os.environ["APPS_SCRIPT_URL"] = saved_url
        if saved_tok is not None:
            os.environ["APPS_SCRIPT_TOKEN"] = saved_tok

    if not (_has_tool("ffmpeg") and _has_tool("ffprobe")):
        print("SKIP pipeline_smoke (ffmpeg/ffprobe not installed)")
        return

    work = Path(tempfile.mkdtemp(prefix="video_pipeline_work_"))
    local_root = Path(tempfile.mkdtemp(prefix="video_pipeline_root_"))
    try:
        env = dict(os.environ)
        env["VIDEO_LOCAL_ROOT"] = str(local_root)
        env["PYTHONPATH"] = str(ROOT)
        cmd = [
            sys.executable, str(ROOT / "src" / "pipeline.py"),
            "--topic", "Phase V0 probe", "--format", "9:16",
            "--stage", "edit_only", "--task-id", "VT1",
            "--work-dir", str(work), "--adapter", "local",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, env=env)
        assert res.returncode == 0, res.stdout + res.stderr
        assert "PIPELINE_OK" in res.stdout, res.stdout
        out = json.loads(res.stdout.split("PIPELINE_OK", 1)[1].strip().splitlines()[0])
        assert out["status"] == "awaiting_approval" and out["awaiting_approval"] is True, out
        assert out["preview_workspace"] == "video_previews", out
        assert out["ckpt_workspace"] == "video_checkpoints", out
        assert (local_root / "05_PREVIEWS" / "preview_VT1.mp4").is_file()
        assert (local_root / "04_CHECKPOINTS" / "ckpt_VT1.tar.gz").is_file()
        assert not (local_root / "06_FINALS" / "video_VT1.mp4").exists()
        lines = (local_root / "07_LOGS" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        kinds = [json.loads(line)["event_type"] for line in lines]
        assert "VIDEO_STAGE" in kinds and "TASK_RESULT" in kinds, kinds

        # build_only uploads the final artifact and reports OK.
        work2 = Path(tempfile.mkdtemp(prefix="video_pipeline_work2_"))
        cmd2 = [
            sys.executable, str(ROOT / "src" / "pipeline.py"),
            "--topic", "Phase V0 build", "--format", "16:9",
            "--stage", "build_only", "--task-id", "VT2",
            "--work-dir", str(work2), "--adapter", "local",
        ]
        res2 = subprocess.run(cmd2, capture_output=True, text=True, env=env)
        shutil.rmtree(work2, ignore_errors=True)
        assert res2.returncode == 0, res2.stdout + res2.stderr
        out2 = json.loads(res2.stdout.split("PIPELINE_OK", 1)[1].strip().splitlines()[0])
        assert out2["status"] == "OK", out2
        assert (local_root / "06_FINALS" / "video_VT2.mp4").is_file()
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(local_root, ignore_errors=True)
    print("PASS get_adapter_and_pipeline_smoke")


def main():
    tests = [
        ("contract and workspaces", test_contract_and_workspaces),
        ("cpp engine build + ffprobe", test_cpp_engine_build_and_ffprobe),
        ("local adapter", test_local_adapter),
        ("bridge retry and token masking", test_bridge_retry_and_masking),
        ("bridge upload/download/quota", test_bridge_upload_download_and_quota),
        ("get_adapter and pipeline smoke", test_get_adapter_and_pipeline_smoke),
    ]
    failed = 0
    passed = 0
    for name, fn in tests:
        try:
            fn()
            passed += 1
        except Exception as exc:
            failed += 1
            print("FAIL %s: %s" % (name, exc))
    print("\nRESULT pass=%d fail=%d" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
