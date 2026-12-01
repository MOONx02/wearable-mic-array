#!/usr/bin/env python3
"""Store a vest take in pieces and report the size on disk.

The board sends one file in order and deletes it from the card only when
`stored` equals the size on the card. A piece that was already stored is
answered again without writing it twice. A gap is refused so the board
retries from the byte count in the reply.

    POST /v1/takes/T0003/audio_00.wav
    Authorization: Bearer <token>
    X-Offset: 0
    <raw bytes>

    {"take": "T0003", "name": "audio_00.wav", "stored": 32768}

    GET /
        a page that lists the takes. The token is typed there and is not stored on the server.
    GET /review
        Vest Review web app: listen to versions, noise report, captions, process button.
    GET /v1/takes
    GET /v1/takes/T0003
    GET /v1/takes/T0003/audio_00.wav?offset=0&n=32768
        the raw bytes, so a review app can pull the take. X-Stored is the whole file.
    POST /v1/takes/T0003/process
        queue vest6_process when VEST_PROCESS_PY points at a Python that can import it.

VEST_TAKES_DIR is where folders are written. VEST_TAKES_TOKEN, or the first
line of VEST_TAKES_TOKEN_FILE, is the bearer token. VEST_TAKES_PORT defaults
to 8780. Optional: VEST_PROCESS_PY, VEST_PROCESS_DIR (repo esp32s3 root containing
tools/vest6_process.py).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

TAKE_RE = re.compile(r"T[0-9]{4}")
NAME_RE = re.compile(
    r"(?:"
    r"audio_[0-9]{2}|"
    r"raw_[68]mic|"
    r"raw_mic(?:_echo_removed)?|"
    r"mic_average|beam(?:_mvdr)?|mic_filter|"
    r"voice_focus(?:_old|_echo_removed)?"
    r")\.wav|"
    r"video\.bin|camera\.bin|info\.txt|receipt\.txt|"
    r"noise_report\.(?:txt|json)|spectrogram\.png|directions\.csv|"
    r"transcript\.txt|subtitles\.srt|captions\.json|highlights\.json"
)
MAX_PIECE = 1024 * 1024

ROOT = Path(os.environ.get("VEST_TAKES_DIR", "/var/lib/vest-takes"))
PORT = int(os.environ.get("VEST_TAKES_PORT", "8780"))
HERE = Path(__file__).resolve().parent
WEB = HERE / "vest_takes_web"
# Optional: serve review.html from this URL so UI updates without re-copying files.
# Default pulls the repo copy from GitHub; set VEST_REVIEW_URL= to disable.
REVIEW_URL = os.environ.get(
    "VEST_REVIEW_URL",
    "https://raw.githubusercontent.com/MOONx02/wearable-mic-array/main/esp32s3/tools/vest_takes_web/review.html",
).strip()
PROCESS_PY = os.environ.get("VEST_PROCESS_PY", "").strip()
PROCESS_DIR = Path(os.environ.get("VEST_PROCESS_DIR", str(HERE.parent)))
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_jobs: dict[str, dict] = {}
_jobs_guard = threading.Lock()
_review_cache: dict = {"at": 0.0, "body": b""}


def token() -> str:
    direct = os.environ.get("VEST_TAKES_TOKEN", "").strip()
    if direct:
        return direct
    path = os.environ.get("VEST_TAKES_TOKEN_FILE", "")
    if path:
        return Path(path).read_text(encoding="utf-8").strip().splitlines()[0]
    raise SystemExit("set VEST_TAKES_TOKEN or VEST_TAKES_TOKEN_FILE")


TOKEN = token()


def file_lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def take_dir(take: str) -> Path:
    path = (ROOT / take).resolve()
    if path.parent != ROOT.resolve() or not TAKE_RE.fullmatch(take):
        raise ValueError(take)
    return path


def content_type(name: str) -> str:
    if name.endswith(".wav"):
        return "audio/wav"
    if name.endswith(".png"):
        return "image/png"
    if name.endswith(".json"):
        return "application/json"
    if name.endswith(".txt") or name.endswith(".csv") or name.endswith(".srt"):
        return "text/plain; charset=utf-8"
    return "application/octet-stream"


def review_html() -> bytes:
    import time
    import urllib.request

    path = WEB / "review.html"
    local = path.read_bytes() if path.is_file() else b""
    if REVIEW_URL:
        now = time.time()
        if _review_cache["body"] and now - float(_review_cache["at"]) < 30:
            return _review_cache["body"]  # type: ignore[return-value]
        try:
            bust = REVIEW_URL + ("&" if "?" in REVIEW_URL else "?") + "v=" + str(int(now // 30))
            req = urllib.request.Request(
                bust,
                headers={
                    "User-Agent": "vest-takes-review/1",
                    "Cache-Control": "no-cache",
                    "Pragma": "no-cache",
                },
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                body = resp.read()
            if b"Vest Review" in body and len(body) > 1000:
                _review_cache["at"] = now
                _review_cache["body"] = body
                return body
        except Exception:
            pass
    if local:
        return local
    if _review_cache["body"]:
        return _review_cache["body"]  # type: ignore[return-value]
    return b"<h1>Vest Review</h1><p>review.html missing on the server.</p>"


def process_available() -> bool:
    return bool(PROCESS_PY) and (PROCESS_DIR / "tools" / "vest6_process.py").is_file()


def run_process_job(job_id: str, take: str) -> None:
    with _jobs_guard:
        job = _jobs[job_id]
        job["status"] = "running"
        job["message"] = f"Processing {take}…"
    folder = take_dir(take)
    log_path = folder / "process.log"
    cmd = [
        PROCESS_PY,
        str(PROCESS_DIR / "tools" / "vest6_process.py"),
        str(folder),
        "--out",
        str(ROOT),
        "--model",
        os.environ.get("VEST_PROCESS_MODEL", "base.en"),
        "--low-priority",
    ]
    try:
        with log_path.open("w", encoding="utf-8") as log:
            log.write(" ".join(cmd) + "\n")
            log.flush()
            proc = subprocess.run(
                cmd,
                cwd=str(PROCESS_DIR),
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=int(os.environ.get("VEST_PROCESS_TIMEOUT", "3600")),
                env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "HF_HUB_DISABLE_TELEMETRY": "1"},
            )
        if proc.returncode != 0:
            raise RuntimeError(f"process exited {proc.returncode}; see process.log")
        with _jobs_guard:
            job["status"] = "done"
            job["message"] = f"{take} processed."
    except Exception as exc:  # noqa: BLE001
        with _jobs_guard:
            job["status"] = "error"
            job["message"] = str(exc)


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Uploaded takes</title>
<style>
  :root { color-scheme: dark; }
  body { margin: 0; background: #0d1117; color: #e6edf3;
    font: 15px -apple-system, system-ui, "Segoe UI", Roboto, sans-serif; }
  main { max-width: 760px; margin: 0 auto; padding: 24px 16px 48px; }
  h1 { font-size: 22px; font-weight: 600; margin: 0 0 6px; }
  p.lead { color: #8b949e; margin: 0 0 18px; }
  form, .take { background: #161b22; border: 1px solid #30363d; border-radius: 10px; padding: 14px; }
  form { display: flex; flex-wrap: wrap; gap: 8px; align-items: end; margin-bottom: 16px; }
  label { display: flex; flex-direction: column; gap: 4px; color: #8b949e; font-size: 13px; flex: 1; min-width: 180px; }
  input { background: #0d1117; color: #e6edf3; border: 1px solid #30363d; border-radius: 8px; padding: 8px 10px; font: inherit; }
  button { background: #1f6feb; color: #fff; border: 0; border-radius: 8px; padding: 9px 14px; font: inherit; cursor: pointer; }
  button.quiet { background: #21262d; color: #e6edf3; border: 1px solid #30363d; }
  button:disabled { opacity: 0.5; cursor: default; }
  #msg { min-height: 1.3em; color: #8b949e; margin: 0 0 12px; }
  #msg.err { color: #ff7b72; }
  .take { margin: 0 0 10px; }
  .take h2 { font-size: 16px; margin: 0 0 4px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  .take h2 .actions { margin-left: auto; display: flex; gap: 6px; }
  .take h2 .actions button { padding: 5px 10px; font-size: 13px; }
  .meta { color: #8b949e; margin: 0 0 8px; }
  table { width: 100%; border-collapse: collapse; }
  td { padding: 4px 0; }
  td.size { text-align: right; color: #8b949e; font-variant-numeric: tabular-nums; white-space: nowrap; padding-left: 12px; }
  td.act { text-align: right; white-space: nowrap; padding-left: 12px; }
  td.act button { padding: 4px 10px; font-size: 12px; }
</style>
</head>
<body>
<main>
  <h1>Uploaded takes</h1>
  <p class="lead">Browse and download takes the vest has uploaded.
    <a href="/review" style="color:#58a6ff">Open Vest Review</a> to listen and compare versions.</p>
  <form id="gate">
    <label>Token <input id="token" type="password" autocomplete="current-password"></label>
    <button type="submit">Show takes</button>
    <button id="refresh" class="quiet" type="button">Refresh</button>
  </form>
  <p id="msg" role="status"></p>
  <div id="list"></div>
</main>
<script>
const tokenBox = document.getElementById("token");
const msg = document.getElementById("msg");
const list = document.getElementById("list");
tokenBox.value = localStorage.getItem("vestTakesToken") || "";
const PIECE = 1048576;

function size(n) {
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
  return (n / 1073741824).toFixed(2) + " GB";
}

function setMsg(text, err) {
  msg.textContent = text || "";
  msg.classList.toggle("err", !!err);
}

async function api(path, asBlob) {
  const res = await fetch(path, { headers: { Authorization: "Bearer " + tokenBox.value.trim() } });
  if (res.status === 401) throw new Error("That token was refused.");
  if (!res.ok) throw new Error("The server answered " + res.status + ".");
  if (asBlob) return res.blob();
  const kind = res.headers.get("content-type") || "";
  if (kind.includes("json")) return res.json();
  return res.arrayBuffer();
}

function infoLine(text) {
  const info = {};
  for (const line of text.split("\\n")) {
    const i = line.indexOf("=");
    if (i > 0) info[line.slice(0, i)] = line.slice(i + 1);
  }
  const bits = [];
  if (info.started) bits.push(info.started.replace("T", " "));
  if (info.mode) bits.push(info.mode);
  if (info.duration_s) bits.push(Number(info.duration_s).toFixed(1) + " s");
  if (info.complete !== "yes") bits.push("not finished");
  return bits.join(" · ");
}

function saveBlob(blob, filename) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

async function downloadFile(take, name, bytes, btn) {
  const label = btn.textContent;
  btn.disabled = true;
  try {
    if (bytes <= PIECE) {
      setMsg("Downloading " + take + "/" + name + "…");
      const blob = await api("/v1/takes/" + take + "/" + name + "?download=1", true);
      saveBlob(blob, take + "_" + name);
      setMsg("Saved " + take + "_" + name + " (" + size(bytes) + ").");
      return;
    }
    const chunks = [];
    let have = 0;
    while (have < bytes) {
      const n = Math.min(PIECE, bytes - have);
      setMsg("Downloading " + take + "/" + name + " · " + size(have) + "/" + size(bytes));
      const buf = await api("/v1/takes/" + take + "/" + name + "?offset=" + have + "&n=" + n);
      chunks.push(new Uint8Array(buf));
      have += n;
    }
    saveBlob(new Blob(chunks), take + "_" + name);
    setMsg("Saved " + take + "_" + name + " (" + size(bytes) + ").");
  } catch (e) {
    setMsg(e.message || "Download failed.", true);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

async function downloadTake(take, files, btn) {
  const entries = Object.entries(files || {}).filter(([n]) => n !== "receipt.txt");
  if (!entries.length) { setMsg("Nothing to download in " + take + ".", true); return; }
  btn.disabled = true;
  try {
    for (let i = 0; i < entries.length; i++) {
      const [name, bytes] = entries[i];
      setMsg("Downloading " + take + " (" + (i + 1) + "/" + entries.length + "): " + name);
      const fake = { textContent: "Download", disabled: false };
      await downloadFile(take, name, bytes, fake);
    }
    setMsg("Saved all files for " + take + ".");
  } finally {
    btn.disabled = false;
  }
}

async function load() {
  setMsg("");
  list.replaceChildren();
  const token = tokenBox.value.trim();
  if (!token) { setMsg("Paste the token, then show the takes.", true); return; }
  let listing;
  try { listing = await api("/v1/takes"); }
  catch (e) { setMsg(e.message || "The server did not answer.", true); return; }
  localStorage.setItem("vestTakesToken", token);
  const takes = (listing.takes || []).slice().reverse();
  if (!takes.length) { setMsg("No takes on the server yet."); return; }
  setMsg(takes.length + " take" + (takes.length === 1 ? "" : "s") + " on the server.");
  for (const item of takes) {
    const card = document.createElement("section");
    card.className = "take";
    const title = document.createElement("h2");
    const nameEl = document.createElement("span");
    nameEl.textContent = item.take;
    const actions = document.createElement("span");
    actions.className = "actions";
    const allBtn = document.createElement("button");
    allBtn.type = "button";
    allBtn.className = "quiet";
    allBtn.textContent = "Download all";
    allBtn.addEventListener("click", () => downloadTake(item.take, item.files, allBtn));
    actions.append(allBtn);
    title.append(nameEl, actions);
    const meta = document.createElement("p");
    meta.className = "meta";
    card.append(title, meta);
    const table = document.createElement("table");
    const files = Object.entries(item.files || {}).sort(([a], [b]) => a.localeCompare(b));
    for (const [name, bytes] of files) {
      const row = document.createElement("tr");
      const a = document.createElement("td");
      const b = document.createElement("td");
      const c = document.createElement("td");
      a.textContent = name;
      b.className = "size";
      b.textContent = size(bytes);
      c.className = "act";
      const dl = document.createElement("button");
      dl.type = "button";
      dl.className = "quiet";
      dl.textContent = "Download";
      dl.addEventListener("click", () => downloadFile(item.take, name, bytes, dl));
      c.append(dl);
      row.append(a, b, c);
      table.append(row);
    }
    card.append(table);
    list.append(card);
    const infoSize = (item.files || {})["info.txt"];
    if (!infoSize) continue;
    api("/v1/takes/" + item.take + "/info.txt?offset=0&n=" + Math.min(infoSize, 8192))
      .then((buf) => { meta.textContent = infoLine(new TextDecoder().decode(buf)); })
      .catch(() => {});
  }
}

document.getElementById("gate").addEventListener("submit", (e) => { e.preventDefault(); load(); });
document.getElementById("refresh").addEventListener("click", load);
if (tokenBox.value) load();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "vest-takes/1"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        print("%s %s" % (self.address_string(), fmt % args), flush=True)

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if "stored" in payload:
            self.send_header("X-Stored", str(payload["stored"]))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if self.headers.get("Authorization", "") == f"Bearer {TOKEN}":
            return True
        self._json(401, {"error": "unauthorized"})
        return False

    def _parts(self) -> tuple[str, str] | None:
        bits = [b for b in self.path.split("?", 1)[0].split("/") if b]
        if len(bits) == 3 and bits[0] == "v1" and bits[1] == "takes":
            return bits[2], ""
        if len(bits) == 4 and bits[0] == "v1" and bits[1] == "takes":
            take, name = bits[2], bits[3]
            if TAKE_RE.fullmatch(take) and NAME_RE.fullmatch(name):
                return take, name
        self._json(404, {"error": "not found"})
        return None

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return
        if path in ("/review", "/review.html"):
            body = review_html()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/health":
            self._json(200, {"ok": True, "process": process_available()})
            return
        if not self._authorized():
            return
        if path == "/v1/takes":
            takes = []
            if ROOT.is_dir():
                for folder in sorted(p for p in ROOT.iterdir() if p.is_dir() and TAKE_RE.fullmatch(p.name)):
                    files = {f.name: f.stat().st_size for f in folder.iterdir() if f.is_file()}
                    takes.append({"take": folder.name, "files": files})
            self._json(200, {"takes": takes, "process": process_available()})
            return
        bits = [b for b in path.split("/") if b]
        if len(bits) == 3 and bits[0] == "v1" and bits[1] == "jobs":
            with _jobs_guard:
                job = dict(_jobs.get(bits[2], {}))
            if not job:
                self._json(404, {"error": "not found"})
                return
            self._json(200, job)
            return
        parsed = self._parts()
        if parsed is None:
            return
        take, name = parsed
        folder = take_dir(take)
        if not name:
            files = {}
            if folder.is_dir():
                files = {f.name: f.stat().st_size for f in folder.iterdir() if f.is_file()}
            self._json(200, {"take": take, "files": files})
            return
        file_path = folder / name
        query = parse_qs(urlsplit(self.path).query)
        if "n" in query:
            try:
                offset = int(query.get("offset", ["0"])[0])
                n = int(query["n"][0])
            except ValueError:
                self._json(400, {"error": "bad piece"})
                return
            if offset < 0 or n < 0 or n > MAX_PIECE or not file_path.is_file():
                self._json(404 if not file_path.is_file() else 400, {"error": "bad piece" if file_path.is_file() else "not found"})
                return
            with file_path.open("rb") as f:
                f.seek(offset)
                data = f.read(n)
            self.send_response(200)
            self.send_header("Content-Type", content_type(name))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Stored", str(file_path.stat().st_size))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            return
        if "download" in query:
            if not file_path.is_file():
                self._json(404, {"error": "not found"})
                return
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type(name))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'attachment; filename="{take}_{name}"')
            self.send_header("X-Stored", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)
            return
        stored = file_path.stat().st_size if file_path.is_file() else 0
        self._json(200, {"take": take, "name": name, "stored": stored})

    def do_POST(self) -> None:  # noqa: N802
        if not self._authorized():
            return
        path = self.path.split("?", 1)[0]
        bits = [b for b in path.split("/") if b]
        if len(bits) == 4 and bits[0] == "v1" and bits[1] == "takes" and TAKE_RE.fullmatch(bits[2]) and bits[3] == "process":
            take = bits[2]
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length:
                self.rfile.read(length)
            if not process_available():
                self._json(503, {
                    "error": "process not installed on this server",
                    "hint": "Set VEST_PROCESS_PY to a Python with numpy/faster-whisper/PySide6 and "
                            "VEST_PROCESS_DIR to the esp32s3 folder, or process on a Mac and upload the artifacts.",
                })
                return
            if not (take_dir(take) / "audio_00.wav").is_file() and not (take_dir(take) / "info.txt").is_file():
                self._json(404, {"error": "take not found"})
                return
            job_id = uuid.uuid4().hex[:12]
            with _jobs_guard:
                _jobs[job_id] = {"id": job_id, "take": take, "status": "queued", "message": "queued", "started": time.time()}
            threading.Thread(target=run_process_job, args=(job_id, take), daemon=True).start()
            self._json(202, {"job": job_id, "status": "queued", "message": f"Process queued for {take}."})
            return
        parsed = self._parts()
        if parsed is None:
            return
        take, name = parsed
        if not name:
            self._json(404, {"error": "not found"})
            return
        try:
            offset = int(self.headers.get("X-Offset", "0"))
        except ValueError:
            self._json(400, {"error": "bad offset"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        if offset < 0 or length < 0 or length > MAX_PIECE:
            self._json(400, {"error": "bad piece"})
            return
        data = self.rfile.read(length)
        if len(data) != length:
            self._json(400, {"error": "short body"})
            return
        folder = take_dir(take)
        file_path = folder / name
        with file_lock(f"{take}/{name}"):
            folder.mkdir(parents=True, exist_ok=True)
            stored = file_path.stat().st_size if file_path.is_file() else 0
            if offset > stored:
                self._json(409, {"take": take, "name": name, "stored": stored, "error": "gap"})
                return
            if offset + length > stored:
                with file_path.open("r+b" if file_path.exists() else "wb") as out:
                    out.seek(offset)
                    out.write(data[stored - offset :])
                    out.truncate()
                stored = file_path.stat().st_size
        self._json(200, {"take": take, "name": name, "stored": stored})


def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"vest takes on :{PORT} -> {ROOT}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
