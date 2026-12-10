"""Local web interface (standard library only). Listens on 127.0.0.1; nothing leaves this PC."""

from __future__ import annotations

import json
import mimetypes
import os
import queue
import threading
import traceback
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import history, lab, library, medal, music, render, tools, media, audio_preview
from .config import WEB_DIR, cache_dir, list_presets, load_preset, load_settings, resolve_dir

SETTINGS = load_settings()
JOBS: dict[str, dict] = {}
JOB_QUEUE: "queue.Queue[str]" = queue.Queue()
STATE_LOCK = threading.Lock()
_LIBRARY: dict = {}
_KILLS: list = []
LAB = lab.LabJobs()
_DOCTOR: list = []
_DOCTOR_LOCK = threading.Lock()


def _doctor() -> list:
    """Dependency check (includes a 1 s test encode): run once, then reuse."""
    with _DOCTOR_LOCK:
        if not _DOCTOR:
            _DOCTOR.extend(tools.doctor())
        return list(_DOCTOR)


# ----------------------------------------------------------------------------- jobs

def _worker():
    while True:
        job_id = JOB_QUEUE.get()
        job = JOBS[job_id]
        if job["progress"].cancel_event.is_set():
            job["status"] = "cancelled"
            continue
        job["status"] = "running"
        try:
            job["result"] = render.render(job["options"], job["progress"], SETTINGS)
            job["status"] = "done"
        except render.Cancelled:
            job["status"] = "cancelled"
            job["progress"].log("Cancelled.")
        except Exception as exc:  # reported to the UI, never swallowed silently
            job["status"] = "error"
            job["error"] = str(exc)
            job["progress"].log("ERROR: " + str(exc))
            job["progress"].log(traceback.format_exc(limit=4))


def _library(force: bool = False) -> dict:
    with STATE_LOCK:
        if force or not _LIBRARY:
            doc = medal.load_clip_document(SETTINGS, force=force)
            kills = library.build_kills(doc, SETTINGS.get("kill_time_offset_s", 0.0))
            _KILLS[:] = kills
            _LIBRARY.clear()
            _LIBRARY.update({"stats": library.library_stats(kills), "summary": doc["summary"],
                             "database": doc["source_database"]})
        return dict(_LIBRARY)


def _kills() -> list:
    if not _KILLS:
        _library()
    return list(_KILLS)


def _browse_music() -> str | None:
    """Native Windows file dialog, run by this local server process."""
    result: dict = {}

    def run():
        import tkinter
        from tkinter import filedialog
        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        result["path"] = filedialog.askopenfilename(
            title="Choose a song", filetypes=[("Audio", "*.mp3 *.wav *.flac *.m4a *.ogg"), ("All files", "*.*")])
        root.destroy()
    t = threading.Thread(target=run)
    t.start()
    t.join()
    return result.get("path") or None


# ----------------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "R6Montage/1.0"

    def log_message(self, fmt, *args):  # keep the console quiet
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0]
        return host in ("127.0.0.1", "localhost")

    def _send_json(self, data, status=200):
        body = json.dumps(data, default=str).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def _send_file(self, path: Path, content_type: str | None = None):
        size = path.stat().st_size
        ctype = content_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(size - int(b), 0)
            end = int(b) if a and b else size - 1
            self.send_response(HTTPStatus.PARTIAL_CONTENT)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        if path.parent == WEB_DIR:
            self.send_header("Cache-Control", "no-cache")   # always revalidate the app's own page/scripts
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with path.open("rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    return
                left -= len(chunk)

    def do_GET(self):
        if not self._host_ok():
            return self.send_error(403)
        path = urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                return self._send_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
            if path == '/samples':
                return self._send_file(WEB_DIR / 'samples.html', 'text/html; charset=utf-8')
            if path == '/audio-tests':
                return self._send_file(WEB_DIR/'audio-tests.html','text/html; charset=utf-8')
            if path in ("/app.js", "/lab.js", "/audio.js", "/style.css", '/samples.js','/audio-tests.js'):
                return self._send_file(WEB_DIR / path.lstrip("/"))
            if path == "/api/state":
                presets = {k: {"name": v["name"], "description": v["description"], "custom": v.get("custom", False),
                               'featured': bool(v.get('featured')),
                               "effects": {e: bool(c.get("enabled", True)) for e, c in v["effects"].items()},
                               "pacing": v["pacing"]} for k, v in list_presets().items()}
                return self._send_json({
                    "presets": presets, "music": [str(p) for p in music.list_music(SETTINGS)],
                    "music_dir": str(resolve_dir(SETTINGS, "music_dir")),
                    "doctor": _doctor(), "effects": render.EFFECT_KEYS,
                    "history_count": len(history.load(SETTINGS)),
                })
            if path == "/api/library":
                return self._send_json(_library())
            if path == "/api/outputs":
                return self._send_json(render.list_outputs(SETTINGS))
            if path.startswith("/api/jobs/"):
                job = JOBS.get(path.split("/")[3])
                if not job:
                    return self._send_json({"error": "unknown job"}, 404)
                p = job["progress"]
                return self._send_json({"status": job["status"], "stage": p.stage, "percent": p.percent,
                                        "message": p.message, "log": p.log_lines[-80:], "error": job.get("error"),
                                        "result": job.get("result"), "mode": job["options"].mode})
            if path == "/api/lab/schema":
                return self._send_json(lab.schema())
            if path == '/api/audio/sources':
                return self._send_json([{'id':s.clip_id,'name':Path(s.video_path).name,'duration':s.duration_s,
                                         'highlight':s.time_s} for s in audio_preview.sources(_kills())])
            if path == "/api/lab/shots":
                q = parse_qs(urlparse(self.path).query)
                base = (q.get("preset") or ["aggressive_velocity"])[0]
                return self._send_json({"shots": lab.list_shots(_kills(), load_preset(base))})
            if path.startswith("/api/lab/preset/"):
                p = load_preset(unquote(path.split("/")[4]))
                return self._send_json({k: p[k] for k in ("id", "name", "description", "speed", "effects", "custom")})
            if path.startswith("/api/lab/jobs/"):
                st = LAB.status(path.split("/")[4])
                return self._send_json(st) if st else self._send_json({"error": "unknown job"}, 404)
            if path.startswith("/lab-media/"):
                lab_dir = cache_dir(SETTINGS, "lab", "previews").resolve()
                target = (lab_dir / unquote(path[len("/lab-media/"):])).resolve()
                if target.parent != lab_dir or target.suffix != ".mp4" or not target.is_file():
                    return self.send_error(404)
                return self._send_file(target, "video/mp4")
            if path.startswith("/media/"):
                out_dir = resolve_dir(SETTINGS, "output_dir").resolve()
                target = (out_dir / unquote(path[len("/media/"):])).resolve()
                if out_dir not in target.parents or not target.is_file():
                    return self.send_error(404)
                return self._send_file(target)
            return self.send_error(404)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)

    def do_POST(self):
        # A custom header forces a CORS preflight, so other websites cannot drive this API.
        if not self._host_ok() or self.headers.get("X-R6M") != "1":
            return self.send_error(403)
        path = urlparse(self.path).path
        try:
            body = self._read_json()
            if path == '/api/audio/info':
                src = audio_preview.source_for(_kills(),body['clip_id'])
                return self._send_json(media.audio_status(media.probe_clip(src.video_path)))
            if path == '/api/audio/preview':
                return self._send_json(audio_preview.create(_kills(),body,SETTINGS))
            if path == '/api/audio/montage':
                return self._send_json(audio_preview.montage(body,SETTINGS))
            if path == "/api/sync":
                return self._send_json(_library(force=True))
            if path == "/api/music/browse":
                return self._send_json({"path": _browse_music()})
            if path == "/api/music/analyze":
                a = music.analyze(body["path"], SETTINGS)
                from .composition import suggest_windows
                profile = load_preset(body.get('preset') or 'clean_velocity').get('composition')
                return self._send_json({k: a[k] for k in ("name", "duration", "bpm", "drops", "energy_curve",
                                                          "energy_curve_step")} | {
                    'beats': len(a['beats']), 'confidence': a.get('confidence'), 'warnings': a.get('warnings', []),
                    'sections': a.get('sections', []),
                    'windows': suggest_windows(a, max(1., min(float(body.get('duration', 45)), 180.)), profile)})
            if path == "/api/plan":
                opts = render.RenderOptions.from_dict(body)
                res = render.plan(opts, render.Progress(), SETTINGS)
                tl = res["timeline"]
                return self._send_json({
                    "duration": tl.duration, "fps": tl.fps, "size": [tl.width, tl.height], "warnings": tl.warnings,
                    "music": tl.music, "kills_available": res["kills_available"], 'structure': tl.structure,
                    "shots": [{"start": s.cut_in / tl.fps, "impact": s.impact_frame / tl.fps,
                               "end": s.cut_out / tl.fps, "transition": s.transition_in["type"],
                               "kills": len(s.shot["kill_ids"]), "sequence": s.shot.get("sequence"),
                               **{k: s.shot[k] for k in ("streak", "headshots", "operator", "map", "date", "score")}}
                              for s in tl.segments]})
            if path == "/api/render":
                opts = render.RenderOptions.from_dict(body)
                job_id = uuid.uuid4().hex[:10]
                JOBS[job_id] = {"options": opts, "progress": render.Progress(), "status": "queued"}
                JOB_QUEUE.put(job_id)
                return self._send_json({"job_id": job_id})
            if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                job = JOBS.get(path.split("/")[3])
                if job:
                    job["progress"].cancel_event.set()
                return self._send_json({"ok": True})
            if path == "/api/open-output":
                os.startfile(resolve_dir(SETTINGS, "output_dir"))  # noqa: S606 (local folder)
                return self._send_json({"ok": True})
            if path == "/api/open-music":
                os.startfile(resolve_dir(SETTINGS, "music_dir"))  # noqa: S606
                return self._send_json({"ok": True})
            if path == "/api/lab/curves":
                return self._send_json(lab.curves_payload(_kills(), body))
            if path == "/api/lab/render":
                return self._send_json({"job_id": LAB.start(_kills(), body, SETTINGS)})
            if path.startswith("/api/lab/jobs/") and path.endswith("/cancel"):
                LAB.cancel(path.split("/")[4])
                return self._send_json({"ok": True})
            if path == "/api/lab/presets":
                try:
                    return self._send_json(lab.save_preset(body.get("name", ""), body.get("description", ""),
                                                           body.get("base", "aggressive_velocity"),
                                                           body.get("overrides") or {},
                                                           overwrite=bool(body.get("overwrite"))))
                except FileExistsError as exc:
                    return self._send_json({"error": str(exc), "exists": True}, 409)
            if path == "/api/lab/presets/delete":
                lab.delete_preset(body.get("id", ""))
                return self._send_json({"ok": True})
            if path == "/api/cache/clear":
                return self._send_json({"freed_mb": render.clear_cache(SETTINGS)})
            if path == "/api/history/clear":
                history.clear(SETTINGS)
                return self._send_json({"ok": True})
            return self.send_error(404)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 400)


def serve(open_browser: bool = True):
    print(f"Loaded local pipeline {render.PIPELINE_VERSION}: {Path(__file__).resolve()}", flush=True)
    host, port = SETTINGS.get("server_host", "127.0.0.1"), int(SETTINGS.get("server_port", 8765))
    threading.Thread(target=_worker, daemon=True).start()
    threading.Thread(target=_doctor, daemon=True).start()   # warm up while the browser opens
    try:
        httpd = ThreadingHTTPServer((host, port), Handler)
    except OSError:
        url = f"http://127.0.0.1:{port}/"
        print(f"Port {port} is busy: the generator is probably already running. Opening {url}")
        if open_browser:
            webbrowser.open(url)
        return
    url = f"http://127.0.0.1:{port}/"
    print(f"R6 Montage Generator running at {url}  (close this window to stop)", flush=True)
    # Keep rendered intermediates under the cache limit (settings.json: cache_limit_gb).
    threading.Thread(target=lambda: render.prune_cache(SETTINGS, min_age_s=0), daemon=True).start()
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
