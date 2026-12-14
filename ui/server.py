"""Novel Studio v2 Local Web UI Server (http://127.0.0.1:8089).

100% Local · 0 Cloud Tokens · Zero extra dependencies (Python stdlib + SQLite FTS5).
- Instant < 1 ms single-chapter Auto-Save & lazy-loaded chapters/versions
- Thai FTS5 Trigram full-text search across 300+ chapters
- Multi-backend Local LLM support (Ollama, LM Studio, llama.cpp, KoboldCpp, Jan, OpenAI-Compatible)
- Co-Writer tools: Write, Continue, Rewrite Selection, Polish, Continuity Check, Extend Arc, Batch Write
"""

import json
import mimetypes
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
UI_DIR = STUDIO_DIR / "ui"
NOVELS_DIR = STUDIO_DIR / "novels"
OUTPUT_DIR = STUDIO_DIR / "output"
SCRIPTS_DIR = STUDIO_DIR / "scripts"
WORK_DIR = STUDIO_DIR / "_work"
REFS_DIR = STUDIO_DIR / "refs"
WRITER_SCRIPT = str(SCRIPTS_DIR / "novel_writer.py")
LLM_CONFIG_PATH = STUDIO_DIR / "llm_config.json"

sys.path.insert(0, str(SCRIPTS_DIR))
import db  # noqa: E402
import exporter  # noqa: E402
import novel_writer  # noqa: E402

PORT = int(os.environ.get("NOVEL_STUDIO_PORT", "8089"))

PROVIDERS = [
    {"id": "ollama", "name": "Ollama (Native)", "default_host": novel_writer.PROVIDER_DEFAULTS["ollama"]},
    {"id": "lmstudio", "name": "LM Studio", "default_host": novel_writer.PROVIDER_DEFAULTS["lmstudio"]},
    {"id": "llamacpp", "name": "llama.cpp / llama-server", "default_host": novel_writer.PROVIDER_DEFAULTS["llamacpp"]},
    {"id": "koboldcpp", "name": "KoboldCpp", "default_host": novel_writer.PROVIDER_DEFAULTS["koboldcpp"]},
    {"id": "jan", "name": "Jan (Local Server)", "default_host": novel_writer.PROVIDER_DEFAULTS["jan"]},
    {"id": "openai_compat", "name": "Custom OpenAI-Compatible (vLLM / LocalAI / อื่น ๆ)", "default_host": novel_writer.PROVIDER_DEFAULTS["openai_compat"]},
]
VALID_PROVIDERS = {p["id"] for p in PROVIDERS}

SKILLS_DIR = novel_writer.SKILLS_DIR
# Strict allowlist: ONLY creative writing & Thai prose skills (hide coding/video/UI/finance skills)
NOVEL_SKILLS = [
    ("somkwak-writer", "สมกวัก-writer (นักเขียนนิยาย)"),
    ("humanizer", "Humanizer (ลบกลิ่นอาย AI)"),
    ("somkwak-poet", "สมกวักนักกวี (ภาษาสละสลวย)"),
    ("match-my-writing-style", "สไตล์การเขียนของฉัน"),
    ("generate-fresh-ideas", "แตกไอเดีย/พล็อตใหม่"),
]

JOB_LOCK = threading.Lock()
JOB_STATE: dict = {
    "running": False,
    "status": "idle",
    "mode": None,
    "progress": 0,
    "progress_label": "",
    "started_at": None,
    "finished_at": None,
    "returncode": None,
    "novel_id": None,
    "chapter_id": None,
    "result_type": None,
    "result_text": None,
    "stream_text": "",
    "logs": [],
}
CURRENT_PROC: subprocess.Popen | None = None


def _update_progress_from_log(line: str, mode: str, tracker: dict) -> None:
    """Parses novel_writer.py stdout lines into smooth 0-100% progress + Thai status label."""
    pct = None
    label = None

    m = re.search(r"Loaded (\d+) local skill", line)
    if m:
        pct = max(tracker["pct"], 14)
        label = f"โหลดสกิลการเขียน {m.group(1)} ตัวเรียบร้อย กำลังส่งให้ AI..."

    m = re.search(r"Stage 1\] Planning Story Bible \+ (\d+) chapters", line)
    if m:
        tracker["total"] = int(m.group(1))
        pct = 18 if "full" in mode else 32
        label = f"กำลังวางโครงเรื่อง + ตัวละคร ({tracker['total']} ตอน)..."

    if "Stage 1b" in line:
        pct = max(tracker["pct"], 25 if "full" in mode else 55)
        label = "กำลังขยายโครงเรื่องให้ครบทุกตอน..."

    if "Saved Story Bible +" in line:
        pct = 24 if "full" in mode else 95
        label = "วาง Story Bible และโครงเรื่องเสร็จแล้ว"

    m = re.search(r"Batch\] Writing (\d+) unwritten chapter", line)
    if m:
        tracker["batch_total"] = max(1, int(m.group(1)))
        tracker["batch_done"] = 0
        pct = 15
        label = f"เริ่มเขียนตอนที่ยังว่าง {tracker['batch_total']} ตอน..."

    m = re.search(r"Chapter (\d+)/(\d+)\] Writing '([^']*)'", line)
    if m:
        cur, tot, title = int(m.group(1)), max(1, int(m.group(2))), m.group(3)
        if tracker.get("batch_total"):
            bt = tracker["batch_total"]
            bd = tracker["batch_done"]
            pct = int(15 + ((bd + 0.25) / bt) * 80)
            label = f"กำลังเขียนตอนที่ {cur} ({bd + 1}/{bt}): {title}"
        elif "full" in mode:
            pct = int(24 + ((cur - 1 + 0.25) / tot) * 72)
            label = f"กำลังเขียนตอนที่ {cur}/{tot}: {title}"
        else:
            pct = 35
            label = f"กำลังเขียนตอนที่ {cur}: {title}"

    m = re.search(r"Chapter (\d+)/(\d+)\] Done \(([\d,]+) chars\)", line)
    if m:
        cur, tot, chars = int(m.group(1)), max(1, int(m.group(2))), m.group(3)
        if tracker.get("batch_total"):
            tracker["batch_done"] = tracker.get("batch_done", 0) + 1
            bt = tracker["batch_total"]
            bd = tracker["batch_done"]
            pct = int(15 + (bd / bt) * 80)
            label = f"เขียนตอนที่ {cur} เสร็จแล้ว ({chars} ตัวอักษร · {bd}/{bt})"
        elif "full" in mode:
            pct = int(24 + (cur / tot) * 72)
            label = f"เขียนตอนที่ {cur}/{tot} เสร็จแล้ว ({chars} ตัวอักษร)"
        else:
            pct = 86
            label = f"เขียนตอนที่ {cur} เสร็จแล้ว ({chars} ตัวอักษร) กำลังอัปเดตความจำ..."

    if "Updated Long-Term Memory" in line:
        pct = max(tracker["pct"], 94 if not tracker.get("batch_total") and "full" not in mode else tracker["pct"])
        label = "อัปเดตความจำระยะยาวและปมเรื่องเรียบร้อย"

    if "· Polish] Refining" in line:
        pct = 35
        label = "กำลังเกลาภาษาและลบกลิ่นอาย AI..."
    elif "· Polish] Done" in line:
        pct = 94
        label = "เกลาภาษาเสร็จแล้ว กำลังบันทึก..."
    elif "· Continue] Continuing" in line:
        pct = 35
        label = "กำลังเขียนต่อจากย่อหน้าล่าสุด..."
    elif "· Continue] Added" in line:
        pct = 94
        label = "เขียนต่อเสร็จแล้ว กำลังบันทึก..."
    elif "· Rewrite Selection] Rewriting" in line:
        pct = 40
        label = "กำลังรีไรต์ท่อนที่เลือก..."
    elif "· Rewrite Selection] Done" in line:
        pct = 96
        label = "รีไรต์ข้อความเสร็จแล้ว!"
    elif "· Continuity Check] Inspecting" in line:
        pct = 40
        label = "กำลังตรวจความต่อเนื่องและพล็อตหลุด..."
    elif "· Continuity Check] Report ready" in line:
        pct = 96
        label = "ตรวจความต่อเนื่องเสร็จแล้ว!"
    elif "· Plot-Hole Audit] Auditing" in line:
        pct = 40
        label = "กำลังตรวจพล็อตหลุดทั้งเรื่อง..."
    elif "· Plot-Hole Audit] Report ready" in line:
        pct = 96
        label = "ตรวจพล็อตหลุดทั้งเรื่องเสร็จแล้ว!"
    elif "· Arc Planner] Extending" in line:
        pct = 35
        label = "กำลังแตกโครงเรื่องภาคถัดไป..."
    elif "· Arc Planner] Added" in line:
        pct = 94
        label = "แตกโครงเรื่องภาคใหม่เสร็จแล้ว กำลังบันทึก..."
    elif "· Title Suggester] Generating" in line:
        pct = 45
        label = "กำลังคิด 5 ชื่อตอนที่น่าดึงดูด..."
    elif "· Title Suggester] Generated" in line:
        pct = 96
        label = "ได้ตัวเลือกชื่อตอนแล้ว!"

    if pct is not None or label is not None:
        with JOB_LOCK:
            if pct is not None:
                tracker["pct"] = max(tracker["pct"], min(98, pct))
                JOB_STATE["progress"] = tracker["pct"]
            if label is not None:
                JOB_STATE["progress_label"] = label


def append_log(line: str) -> None:
    with JOB_LOCK:
        JOB_STATE["logs"].append(line)
        if len(JOB_STATE["logs"]) > 600:
            JOB_STATE["logs"] = JOB_STATE["logs"][-600:]


def load_llm_config() -> dict:
    default = {
        "provider": "ollama",
        "host": "http://127.0.0.1:11434",
        "model": "",
        "api_key": "",
    }
    if LLM_CONFIG_PATH.exists():
        try:
            saved = json.loads(LLM_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                default.update({k: v for k, v in saved.items() if k in default})
        except Exception:
            pass
    if default["provider"] not in VALID_PROVIDERS:
        default["provider"] = "ollama"
    return default


def save_llm_config(cfg: dict) -> dict:
    cur = load_llm_config()
    for k in ("provider", "host", "model", "api_key"):
        if k in cfg and cfg[k] is not None:
            cur[k] = str(cfg[k]).strip()
    if cur["provider"] not in VALID_PROVIDERS:
        cur["provider"] = "ollama"
    if not cur["host"]:
        cur["host"] = novel_writer.PROVIDER_DEFAULTS.get(cur["provider"], "http://127.0.0.1:11434")
    LLM_CONFIG_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return cur


def query_llm_models(provider: str, host: str, api_key: str = "") -> tuple[bool, list[str], str]:
    try:
        models = novel_writer.get_local_models(provider, host, api_key)
        return True, models, ""
    except Exception as exc:
        return False, [], str(exc)


def list_local_skills() -> list[dict]:
    if not SKILLS_DIR.exists():
        return []
    items = []
    for idx, (folder_id, label) in enumerate(NOVEL_SKILLS):
        skill_md = SKILLS_DIR / folder_id / "SKILL.md"
        if not skill_md.exists():
            continue
        try:
            items.append({
                "id": folder_id,
                "name": label,
                "size_kb": round(skill_md.stat().st_size / 1024, 1),
                "priority": idx,
            })
        except Exception:
            pass
    return items


def list_outputs() -> list[dict]:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    exts = {".md", ".txt", ".html", ".epub", ".json"}
    entries = []
    for p in OUTPUT_DIR.iterdir():
        if p.is_file() and p.suffix.lower() in exts:
            entries.append((p, p.stat()))
    entries.sort(key=lambda item: item[1].st_mtime, reverse=True)
    return [
        {
            "name": p.name,
            "ext": p.suffix.lower().lstrip("."),
            "size_kb": round(st.st_size / 1024, 1),
            "mtime": int(st.st_mtime),
            "url": f"/output/{urllib.parse.quote(p.name)}",
        }
        for p, st in entries
    ]


def resolve_llm_args(body: dict) -> tuple[str, str, str, str]:
    cfg = load_llm_config()
    provider = (body.get("provider") or cfg["provider"]).strip()
    if provider not in VALID_PROVIDERS:
        provider = "ollama"
    host = (body.get("host") or cfg["host"] or novel_writer.PROVIDER_DEFAULTS[provider]).strip()
    api_key = body.get("api_key") if body.get("api_key") is not None else cfg["api_key"]
    model = (body.get("model") or body.get("ollama_model") or cfg["model"]).strip()
    return provider, host, model, api_key


def run_writer_job(
    cmd: list[str],
    mode: str,
    *,
    novel_id: int | None = None,
    chapter_id: int | None = None,
    work_json: Path | None = None,
    baseline_data: dict | None = None,
    snapshot_label: str | None = None,
    result_file: Path | None = None,
    result_type: str | None = None,
    api_key: str = "",
    cleanup_files: list[Path] | None = None,
) -> None:
    global CURRENT_PROC
    with JOB_LOCK:
        JOB_STATE.update({
            "running": True,
            "status": "running",
            "mode": mode,
            "progress": 6,
            "progress_label": f"กำลังเริ่มต้น ({mode})...",
            "started_at": time.time(),
            "finished_at": None,
            "returncode": None,
            "novel_id": novel_id,
            "chapter_id": chapter_id,
            "result_type": result_type,
            "result_text": None,
            "stream_text": "",
            "logs": [f"[Novel Studio] Starting {mode}...", f"> {' '.join(cmd)}"],
        })
    tracker = {"pct": 6, "total": 1, "batch_total": 0, "batch_done": 0}

    def _sync_work_json(cur_id: int | None) -> int | None:
        if not work_json or not work_json.exists() or result_file or result_type == "ghost_preview":
            return cur_id
        try:
            updated = json.loads(work_json.read_text(encoding="utf-8"))
            if cur_id is not None and baseline_data is not None:
                return db.sync_job_result(cur_id, updated, baseline_data, snapshot_label=snapshot_label)
            return db.import_novel_dict(updated, novel_id=cur_id, snapshot_label=snapshot_label)
        except Exception:
            return cur_id

    try:
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        if api_key:
            env["NOVEL_LLM_API_KEY"] = api_key
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(STUDIO_DIR),
            env=env,
        )
        CURRENT_PROC = proc
        assert proc.stdout is not None
        synced_novel_id = novel_id
        for raw_line in proc.stdout:
            line = raw_line.rstrip("\r\n")
            if not line:
                continue
            if line == "__STREAM_RESET__":
                with JOB_LOCK:
                    JOB_STATE["stream_text"] = ""
                continue
            if line.startswith("__STREAM__:"):
                try:
                    chunk = json.loads(line[len("__STREAM__:"):])
                    if isinstance(chunk, str):
                        with JOB_LOCK:
                            JOB_STATE["stream_text"] = (JOB_STATE["stream_text"] + chunk)[-12000:]
                except Exception:
                    pass
                continue
            append_log(line)
            _update_progress_from_log(line, mode, tracker)
            # Sync only after atomic save_novel completes
            if "[Novel Studio · Sync]" in line:
                synced_novel_id = _sync_work_json(synced_novel_id)
                with JOB_LOCK:
                    JOB_STATE["novel_id"] = synced_novel_id
        rc = proc.wait()

        result_text = None
        if rc == 0 and result_file and result_file.exists():
            result_text = result_file.read_text(encoding="utf-8")
        elif rc == 0 and result_type == "ghost_preview" and work_json and work_json.exists():
            try:
                updated = json.loads(work_json.read_text(encoding="utf-8"))
                chs = updated.get("chapters") or []
                target_ch = next((c for c in chs if chapter_id and c.get("id") == chapter_id), None)
                if not target_ch and chs:
                    target_ch = chs[0]
                if target_ch:
                    result_text = json.dumps({
                        "mode": mode,
                        "content": target_ch.get("content") or "",
                        "summary": target_ch.get("summary") or "",
                    }, ensure_ascii=False)
            except Exception:
                pass
        else:
            synced_novel_id = _sync_work_json(synced_novel_id)

        with JOB_LOCK:
            JOB_STATE["running"] = False
            JOB_STATE["finished_at"] = time.time()
            JOB_STATE["returncode"] = rc
            JOB_STATE["novel_id"] = synced_novel_id
            JOB_STATE["result_text"] = result_text
            JOB_STATE["status"] = "done" if rc == 0 else "error"
            JOB_STATE["progress"] = 100 if rc == 0 else tracker["pct"]
            JOB_STATE["progress_label"] = "เสร็จสิ้นเรียบร้อย!" if rc == 0 else f"หยุดทำงาน (code {rc})"
            if rc == 0:
                JOB_STATE["logs"].append(f"[Novel Studio] DONE! ({mode})")
            else:
                JOB_STATE["logs"].append(f"[Novel Studio] Job exited with code {rc}")
    except Exception as exc:
        with JOB_LOCK:
            JOB_STATE["running"] = False
            JOB_STATE["finished_at"] = time.time()
            JOB_STATE["returncode"] = 1
            JOB_STATE["status"] = "error"
            JOB_STATE["logs"].append(f"[ERROR] {exc}")
    finally:
        CURRENT_PROC = None
        for p in cleanup_files or []:
            try:
                if p and p.exists():
                    p.unlink()
            except OSError:
                pass


class NovelStudioHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def send_json(self, obj: dict, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b"{}"
        return json.loads(body.decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/" or path == "/index.html":
            html_bytes = (UI_DIR / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if path == "/api/status":
            cfg = load_llm_config()
            llm_ok, llm_models, llm_err = query_llm_models(cfg["provider"], cfg["host"], cfg["api_key"])
            with JOB_LOCK:
                job = dict(JOB_STATE)
                job["logs"] = JOB_STATE["logs"][-150:]
            self.send_json({
                "ok": True,
                "providers": PROVIDERS,
                "llm_config": cfg,
                "llm_running": llm_ok,
                "llm_models": llm_models,
                "llm_error": llm_err,
                "skills": list_local_skills(),
                "novels": db.list_novels(),
                "outputs": list_outputs(),
                "job": job,
            })
            return

        if path == "/api/job":
            with JOB_LOCK:
                job = dict(JOB_STATE)
                job["logs"] = JOB_STATE["logs"][-150:]
            self.send_json({
                "ok": True,
                "job": job,
                "novels": db.list_novels(),
                "outputs": list_outputs(),
            })
            return

        if path == "/api/llm/models":
            qs = urllib.parse.parse_qs(parsed.query)
            cfg = load_llm_config()
            provider = (qs.get("provider", [cfg["provider"]])[0] or "ollama").strip()
            if provider not in VALID_PROVIDERS:
                provider = "ollama"
            host = (qs.get("host", [""])[0] or novel_writer.PROVIDER_DEFAULTS[provider]).strip()
            api_key = qs.get("api_key", [""])[0] or ""
            llm_ok, llm_models, llm_err = query_llm_models(provider, host, api_key)
            self.send_json({
                "ok": True,
                "provider": provider,
                "host": host,
                "running": llm_ok,
                "models": llm_models,
                "error": llm_err,
            })
            return

        # GET /api/novel/<id> (fast metadata + chapter list without prose)
        m = re.match(r"^/api/novel/(\d+)$", path)
        if m:
            nid = int(m.group(1))
            meta = db.get_novel_meta(nid)
            if not meta:
                self.send_json({"ok": False, "error": "ไม่พบนิยาย"}, 404)
                return
            self.send_json({"ok": True, "novel": meta})
            return

        # GET /api/novel/<id>/full (all chapters prose for Read-All-Chapters preview)
        m = re.match(r"^/api/novel/(\d+)/full$", path)
        if m:
            nid = int(m.group(1))
            full = db.export_novel_dict(nid)
            if not full:
                self.send_json({"ok": False, "error": "ไม่พบนิยาย"}, 404)
                return
            self.send_json({"ok": True, "novel": full})
            return

        # GET /api/novel/<id>/search?q=...
        m = re.match(r"^/api/novel/(\d+)/search$", path)
        if m:
            nid = int(m.group(1))
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get("q", [""])[0] or "").strip()
            t0 = time.perf_counter()
            res = db.search_novel(nid, q)
            ms = round((time.perf_counter() - t0) * 1000, 2)
            self.send_json({"ok": True, "query": q, "elapsed_ms": ms, **res})
            return

        # GET /api/novel/<id>/backup-json
        m = re.match(r"^/api/novel/(\d+)/backup-json$", path)
        if m:
            nid = int(m.group(1))
            data = db.export_novel_dict(nid)
            if not data:
                self.send_json({"ok": False, "error": "ไม่พบนิยาย"}, 404)
                return
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            fname = f"{db.slugify(data.get('title') or 'novel')}_backup.json"
            out_p = OUTPUT_DIR / fname
            out_p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            self.send_json({"ok": True, "filename": fname, "url": f"/output/{urllib.parse.quote(fname)}", "outputs": list_outputs()})
            return

        # GET /api/chapter/<chapter_id>
        m = re.match(r"^/api/chapter/(\d+)$", path)
        if m:
            ch = db.get_chapter(int(m.group(1)))
            if not ch:
                self.send_json({"ok": False, "error": "ไม่พบตอน"}, 404)
                return
            self.send_json({"ok": True, "chapter": ch})
            return

        # GET /api/chapter/<chapter_id>/versions
        m = re.match(r"^/api/chapter/(\d+)/versions$", path)
        if m:
            vers = db.list_chapter_versions(int(m.group(1)))
            self.send_json({"ok": True, "versions": vers})
            return

        if path.startswith("/output/"):
            fname = urllib.parse.unquote(path[len("/output/"):])
            out_file = (OUTPUT_DIR / Path(fname).name).resolve()
            if not out_file.exists() or out_file.parent != OUTPUT_DIR.resolve():
                self.send_error(404)
                return
            data = out_file.read_bytes()
            ctype = mimetypes.guess_type(str(out_file))[0] or "application/octet-stream"
            if out_file.suffix.lower() in (".md", ".txt", ".html", ".json"):
                ctype = f"{ctype}; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            if out_file.suffix.lower() in (".epub", ".json"):
                self.send_header("Content-Disposition", f'attachment; filename="{urllib.parse.quote(out_file.name)}"')
            self.end_headers()
            self.wfile.write(data)
            return

        self.send_error(404)

    def do_POST(self) -> None:
        try:
            self._handle_post()
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            self.send_json({"ok": False, "error": f"ข้อมูลไม่ถูกต้อง: {exc}"}, 400)

    def _handle_post(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/llm/config":
            body = self.read_json_body()
            saved = save_llm_config(body)
            llm_ok, llm_models, llm_err = query_llm_models(saved["provider"], saved["host"], saved["api_key"])
            self.send_json({
                "ok": True,
                "llm_config": saved,
                "running": llm_ok,
                "models": llm_models,
                "error": llm_err,
            })
            return

        if path == "/api/novel/create":
            body = self.read_json_body()
            nid = db.create_novel(body)
            self.send_json({"ok": True, "novel": db.get_novel_meta(nid), "novels": db.list_novels()})
            return

        if path == "/api/novel/import-json":
            body = self.read_json_body()
            data = body.get("data")
            if not isinstance(data, dict):
                self.send_json({"ok": False, "error": "ไฟล์ JSON ไม่ถูกต้อง"}, 400)
                return
            nid = db.import_novel_dict(data)
            self.send_json({"ok": True, "novel": db.get_novel_meta(nid), "novels": db.list_novels()})
            return

        # POST /api/novel/<id>/meta
        m = re.match(r"^/api/novel/(\d+)/meta$", path)
        if m:
            nid = int(m.group(1))
            body = self.read_json_body()
            db.update_novel_meta(nid, body)
            self.send_json({"ok": True, "novels": db.list_novels()})
            return

        # POST /api/novel/<id>/ref-file/upload
        m = re.match(r"^/api/novel/(\d+)/ref-file/upload$", path)
        if m:
            nid = int(m.group(1))
            body = self.read_json_body()
            raw_name = Path((body.get("filename") or "ref.txt").strip()).name
            ext = Path(raw_name).suffix.lower() or ".txt"
            if ext not in (".txt", ".md", ".json", ".csv"):
                self.send_json({"ok": False, "error": "รองรับเฉพาะไฟล์ .txt, .md, .json, .csv"}, 400)
                return
            content = body.get("content")
            if not isinstance(content, str) or not content.strip():
                self.send_json({"ok": False, "error": "ไฟล์ว่างเปล่า"}, 400)
                return
            REFS_DIR.mkdir(parents=True, exist_ok=True)
            safe_stem = db.slugify(Path(raw_name).stem, 40)
            dest = (REFS_DIR / f"n{nid}_{safe_stem}{ext}").resolve()
            dest.write_text(content, encoding="utf-8")
            self.send_json({"ok": True, "name": raw_name, "path": str(dest), "chars": len(content)})
            return

        # POST /api/novel/<id>/rename-character
        m = re.match(r"^/api/novel/(\d+)/rename-character$", path)
        if m:
            body = self.read_json_body()
            old_name = (body.get("old_name") or "").strip()
            new_name = (body.get("new_name") or "").strip()
            if not old_name or not new_name or old_name == new_name:
                self.send_json({"ok": False, "error": "กรุณาระบุชื่อเดิมและชื่อใหม่ให้ต่างกัน"}, 400)
                return
            res = db.rename_character_across_novel(int(m.group(1)), old_name, new_name)
            self.send_json({"ok": True, **res})
            return

        # POST /api/novel/<id>/delete
        m = re.match(r"^/api/novel/(\d+)/delete$", path)
        if m:
            db.delete_novel(int(m.group(1)))
            self.send_json({"ok": True, "novels": db.list_novels()})
            return

        # POST /api/novel/<id>/chapter/create
        m = re.match(r"^/api/novel/(\d+)/chapter/create$", path)
        if m:
            nid = int(m.group(1))
            body = self.read_json_body()
            ch = db.create_chapter(nid, body)
            self.send_json({"ok": True, "chapter": ch, "novel": db.get_novel_meta(nid), "novels": db.list_novels()})
            return

        # POST /api/chapter/<id>/save (instant < 1ms Auto-Save)
        m = re.match(r"^/api/chapter/(\d+)/save$", path)
        if m:
            cid = int(m.group(1))
            body = self.read_json_body()
            ch = db.save_chapter(cid, body, snapshot_label=body.get("snapshot_label"))
            if not ch:
                self.send_json({"ok": False, "error": "ไม่พบตอน"}, 404)
                return
            self.send_json({"ok": True, "chapter": ch})
            return

        # POST /api/chapter/<id>/delete
        m = re.match(r"^/api/chapter/(\d+)/delete$", path)
        if m:
            nid = db.delete_chapter(int(m.group(1)))
            if nid is None:
                self.send_json({"ok": False, "error": "ไม่พบตอน"}, 404)
                return
            self.send_json({"ok": True, "novel": db.get_novel_meta(nid), "novels": db.list_novels()})
            return

        # POST /api/chapter/<id>/move
        m = re.match(r"^/api/chapter/(\d+)/move$", path)
        if m:
            body = self.read_json_body()
            nid = db.move_chapter(int(m.group(1)), int(body.get("direction") or 0))
            if nid is None:
                self.send_json({"ok": False, "error": "ไม่พบตอน"}, 404)
                return
            self.send_json({"ok": True, "novel": db.get_novel_meta(nid)})
            return

        # POST /api/chapter/<id>/restore
        m = re.match(r"^/api/chapter/(\d+)/restore$", path)
        if m:
            cid = int(m.group(1))
            body = self.read_json_body()
            ch = db.restore_chapter_version(cid, int(body.get("version_id") or 0))
            if not ch:
                self.send_json({"ok": False, "error": "ไม่พบเวอร์ชั่น"}, 404)
                return
            self.send_json({"ok": True, "chapter": ch, "versions": db.list_chapter_versions(cid)})
            return

        # === AI JOBS ===
        if path == "/api/generate-novel":
            body = self.read_json_body()
            topic = (body.get("topic") or "").strip()
            if not topic:
                self.send_json({"ok": False, "error": "กรุณาพิมพ์พล็อตหรือไอเดียนิยายก่อนครับ"}, 400)
                return
            with JOB_LOCK:
                if JOB_STATE["running"]:
                    self.send_json({"ok": False, "error": "Local LLM กำลังทำงานอื่นอยู่ครับ รอสักครู่หรือกดหยุดก่อน"}, 409)
                    return
                JOB_STATE["running"] = True
            started = False
            try:
                mode = body.get("mode") if body.get("mode") in ("outline", "full") else "outline"
                WORK_DIR.mkdir(parents=True, exist_ok=True)
                work_json = WORK_DIR / f"gen_{int(time.time())}.json"
                provider, host, model, api_key = resolve_llm_args(body)

                cmd = [
                    sys.executable, WRITER_SCRIPT,
                    "--mode", mode,
                    "--novel", str(work_json),
                    "--topic", topic,
                    "--genre", body.get("genre") or "นิยายร่วมสมัย / ดราม่า",
                    "--pov", body.get("pov") or "บุรุษที่ 3 (จำกัดมุมมองตัวเอก)",
                    "--tone", body.get("tone") or "ละเมียดละไม อ่านลื่น ชวนติดตาม",
                    "--chapters", str(int(body.get("chapters") or 5)),
                    "--length", body.get("length") or "medium",
                    "--provider", provider,
                    "--host", host,
                ]
                if model:
                    cmd += ["--model", model]
                if body.get("skills"):
                    sval = ",".join(body["skills"]) if isinstance(body["skills"], list) else str(body["skills"])
                    if sval.strip():
                        cmd += ["--skills", sval.strip()]
                if body.get("instruction") and cli_mode != "fix-batch":
                    cmd += ["--instruction", body["instruction"]]

                threading.Thread(
                    target=run_writer_job,
                    args=(cmd, f"{mode} (new novel)"),
                    kwargs={"work_json": work_json, "api_key": api_key, "cleanup_files": [work_json]},
                    daemon=True,
                ).start()
                started = True
                self.send_json({"ok": True})
            finally:
                if not started:
                    with JOB_LOCK:
                        JOB_STATE["running"] = False
            return

        if path in (
            "/api/extend-outline",
            "/api/write-batch",
            "/api/fix-batch",
            "/api/write-chapter",
            "/api/polish-chapter",
            "/api/continue-chapter",
            "/api/rewrite-selection",
            "/api/check-continuity",
            "/api/check-plot-holes",
            "/api/suggest-titles",
            "/api/illustrate-chapter",
            "/api/auto-relationships",
            "/api/auto-characters",
        ):
            body = self.read_json_body()
            novel_id = int(body.get("novel_id") or 0)
            chapter_id = int(body.get("chapter_id") or 0) or None
            data = db.export_novel_dict(novel_id)
            if not data:
                self.send_json({"ok": False, "error": "ไม่พบนิยายในฐานข้อมูล"}, 404)
                return

            with JOB_LOCK:
                if JOB_STATE["running"]:
                    self.send_json({"ok": False, "error": "Local LLM กำลังทำงานอื่นอยู่ครับ รอสักครู่หรือกดหยุดก่อน"}, 409)
                    return
                JOB_STATE["running"] = True

            started = False
            try:
                WORK_DIR.mkdir(parents=True, exist_ok=True)
                work_json = WORK_DIR / f"novel_{novel_id}.json"
                work_json.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

                provider, host, model, api_key = resolve_llm_args(body)
                ch_num = int(body.get("chapter_number") or 1)
                if chapter_id:
                    ch_obj = db.get_chapter(chapter_id)
                    if ch_obj:
                        ch_num = int(ch_obj["number"])

                mode_map = {
                    "/api/extend-outline": ("extend-outline", None, None),
                    "/api/write-batch": ("write-batch", "ก่อน Batch Write", None),
                    "/api/fix-batch": ("fix-batch", "ก่อน Batch Fix พล็อต", None),
                    "/api/write-chapter": ("write-chapter", "ก่อน AI เขียนทั้งตอน", "ghost_preview"),
                    "/api/polish-chapter": ("polish-chapter", "ก่อน AI เกลาภาษา", "ghost_preview"),
                    "/api/continue-chapter": ("continue-chapter", "ก่อน AI เขียนต่อ", "ghost_preview"),
                    "/api/rewrite-selection": ("rewrite-selection", None, "rewrite_selection"),
                    "/api/check-continuity": ("check-continuity", None, "continuity_report"),
                    "/api/check-plot-holes": ("check-plot-holes", None, "continuity_report"),
                    "/api/suggest-titles": ("suggest-titles", None, "title_suggestions"),
                    "/api/illustrate-chapter": ("illustrate-chapter", None, "chapter_illustration"),
                    "/api/auto-relationships": ("auto-relationships", None, None),
                    "/api/auto-characters": ("auto-characters", None, None),
                }
                cli_mode, snap_label, result_type = mode_map[path]

                cmd = [
                    sys.executable, WRITER_SCRIPT,
                    "--mode", cli_mode,
                    "--novel", str(work_json),
                    "--provider", provider,
                    "--host", host,
                ]
                result_file: Path | None = None
                cleanup_files: list[Path] = []

                if cli_mode == "extend-outline":
                    cmd += [
                        "--chapters", str(int(body.get("chapters") or 10)),
                        "--arc-title", (body.get("arc_title") or "").strip(),
                        "--volume", str(int(body.get("volume") or 1)),
                    ]
                elif cli_mode == "write-batch":
                    cmd += ["--count", str(int(body.get("count") or 5)), "--length", body.get("length") or "medium"]
                elif cli_mode == "fix-batch":
                    raw_nums = body.get("chapter_numbers") or []
                    nums = [str(int(x)) for x in raw_nums if str(x).strip().isdigit()]
                    if not nums:
                        self.send_json({"ok": False, "error": "กรุณาระบุเลขตอนที่ต้องการแก้ไขอย่างน้อย 1 ตอน"}, 400)
                        return
                    cmd += ["--chapter-list", ",".join(nums)]
                    inst_text = (body.get("instruction") or "").strip()
                    if inst_text:
                        inst_file = Path(tempfile.gettempdir()) / f"novel_fix_inst_{int(time.time()*1000)}.txt"
                        inst_file.write_text(inst_text, encoding="utf-8")
                        cleanup_files.append(inst_file)
                        cmd += ["--instruction-file", str(inst_file)]
                else:
                    cmd += ["--chapter", str(ch_num), "--length", body.get("length") or "medium"]

                if cli_mode == "rewrite-selection":
                    sel_text = (body.get("selection") or "").strip()
                    if not sel_text:
                        self.send_json({"ok": False, "error": "กรุณาลากคลุมข้อความที่ต้องการรีไรต์ก่อนครับ"}, 400)
                        return
                    sel_file = Path(tempfile.gettempdir()) / f"novel_sel_{int(time.time()*1000)}.txt"
                    sel_file.write_text(sel_text, encoding="utf-8")
                    result_file = WORK_DIR / f"rewrite_res_{int(time.time()*1000)}.txt"
                    cleanup_files.extend([sel_file, result_file])
                    cmd += ["--selection-file", str(sel_file), "--result-file", str(result_file)]
                elif cli_mode in ("check-continuity", "check-plot-holes"):
                    result_file = WORK_DIR / f"continuity_res_{int(time.time()*1000)}.txt"
                    cleanup_files.append(result_file)
                    cmd += ["--result-file", str(result_file)]
                elif cli_mode == "suggest-titles":
                    result_file = WORK_DIR / f"titles_res_{int(time.time()*1000)}.json"
                    cleanup_files.append(result_file)
                    cmd += ["--result-file", str(result_file)]
                elif cli_mode == "illustrate-chapter":
                    result_file = WORK_DIR / f"illust_res_{int(time.time()*1000)}.svg"
                    cleanup_files.append(result_file)
                    cmd += ["--result-file", str(result_file)]

                if model:
                    cmd += ["--model", model]
                if body.get("skills"):
                    sval = ",".join(body["skills"]) if isinstance(body["skills"], list) else str(body["skills"])
                    if sval.strip():
                        cmd += ["--skills", sval.strip()]
                if body.get("instruction") and cli_mode != "fix-batch":
                    cmd += ["--instruction", body["instruction"]]

                threading.Thread(
                    target=run_writer_job,
                    args=(cmd, f"{cli_mode} (Ch.{ch_num})" if chapter_id else cli_mode),
                    kwargs={
                        "novel_id": novel_id,
                        "chapter_id": chapter_id,
                        "work_json": work_json,
                        "baseline_data": data,
                        "snapshot_label": snap_label,
                        "result_file": result_file,
                        "result_type": result_type,
                        "api_key": api_key,
                        "cleanup_files": cleanup_files,
                    },
                    daemon=True,
                ).start()
                started = True
                self.send_json({"ok": True})
            finally:
                if not started:
                    with JOB_LOCK:
                        JOB_STATE["running"] = False
            return

        if path == "/api/export-novel":
            body = self.read_json_body()
            novel_id = int(body.get("novel_id") or 0)
            data = db.export_novel_dict(novel_id)
            if not data:
                self.send_json({"ok": False, "error": "ไม่พบนิยายให้ Export"}, 404)
                return
            fmt = body.get("format") or "all"
            if fmt not in ("md", "txt", "html", "epub", "all"):
                self.send_json({"ok": False, "error": "รูปแบบไฟล์ไม่รองรับ"}, 400)
                return
            from_ch = int(body["from_chapter"]) if body.get("from_chapter") else None
            to_ch = int(body["to_chapter"]) if body.get("to_chapter") else None
            vol_label = (body.get("volume_label") or "").strip()
            base_title = db.slugify(data.get("title") or "novel")
            if vol_label:
                stem = f"{base_title}_{db.slugify(vol_label, 18)}"
            elif from_ch or to_ch:
                stem = f"{base_title}_ch{from_ch or 1}-{to_ch or len(data.get('chapters') or [])}"
            else:
                stem = base_title
            created = exporter.export_novel(
                data, fmt, OUTPUT_DIR, stem, from_chapter=from_ch, to_chapter=to_ch, volume_label=vol_label
            )
            append_log(f"[Exporter] Exported ({fmt}): {', '.join(p.name for p in created)}")
            self.send_json({"ok": True, "files": [p.name for p in created], "outputs": list_outputs()})
            return

        if path == "/api/open-folder":
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["explorer", str(OUTPUT_DIR)])
            self.send_json({"ok": True})
            return

        if path == "/api/stop-job":
            global CURRENT_PROC
            if CURRENT_PROC and CURRENT_PROC.poll() is None:
                CURRENT_PROC.terminate()
                append_log("[Novel Studio] Job terminated by user.")
            self.send_json({"ok": True})
            return

        self.send_error(404)


def main() -> None:
    db.init_db()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    url = f"http://127.0.0.1:{PORT}"
    server = ThreadingHTTPServer(("127.0.0.1", PORT), NovelStudioHandler)
    print("==================================================")
    print("  Novel Studio v2 (SQLite + FTS5 · 0 Cloud Tokens)")
    print(f"  URL: {url}")
    print("  Press Ctrl+C to stop.")
    print("==================================================")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Novel Studio UI...")
        server.server_close()


if __name__ == "__main__":
    main()
