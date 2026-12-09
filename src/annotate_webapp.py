r"""
annotate_webapp.py

Small local website: upload ONE paper (PDF) and get the research-software gate
plus every typology dimension of prompts/category_schema.yaml annotated.

It reuses the pipeline's own pieces, so a web annotation is the same thing the
batch pipeline produces for a corpus paper:
    pdf_to_paper()            -> PDF text/title/abstract extraction
    fill_user_prompt()        -> the rse_typology prompt with the live schema
    extract_json_from_response / flatten_annotation -> parse + flat columns

Two backends:
    --backend saia    SAIA / KISSKI chat-ai (OpenAI-compatible). Token from
                      SAIA_TOKEN / SAIA_API_KEY (pipeline_menu.py asks for it).
                      Spends tokens: one call per uploaded paper.
    --backend ollama  a local Ollama server (default http://localhost:11434).
                      Ollama puts the model on the GPU when it finds a usable one
                      and falls back to the CPU otherwise; the page shows which
                      one it actually used. --cpu forces the CPU.

The server binds to 127.0.0.1 only: with the SAIA backend anyone who can reach
the page spends your token. Stdlib only (http.server), no extra dependencies.

    python src/annotate_webapp.py --backend saia
    python src/annotate_webapp.py --backend ollama --model llama3.1:8b
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import annotate_lni as al  # noqa: E402
import categories as cat  # noqa: E402
import preflight  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "webapp_static"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"  # not "localhost": IPv6-first lookup costs ~2 s per call on Windows
DEFAULT_OLLAMA_MODEL = "llama3.1:8b"
MAX_UPLOAD_BYTES = 60 * 1024 * 1024
TEMPERATURE, SEED, TOP_P = 0, 42, 1.0  # same sampling as the batch pipeline


# =============================================================================
# Ollama helpers (native API: it lets us set num_ctx, which the OpenAI-compatible
# endpoint cannot - and the default 2-4k context would silently truncate a paper)
# =============================================================================

def _http_json(url: str, payload: dict | None = None, timeout: float = 10.0) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def ollama_reachable(base: str) -> bool:
    try:
        _http_json(f"{base}/api/version", timeout=3)
        return True
    except Exception:
        return False


def ensure_ollama_running(base: str) -> bool:
    """Start `ollama serve` in the background if the server is not up yet."""
    if ollama_reachable(base):
        return True
    exe = shutil.which("ollama")
    if not exe:
        local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        exe = str(local) if local.is_file() else None
    if not exe:
        print("!! Ollama is not installed (https://ollama.com/download).")
        return False
    print(f"Ollama not reachable at {base}; starting 'ollama serve' ...")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, creationflags=flags)
    for _ in range(30):
        time.sleep(0.5)
        if ollama_reachable(base):
            return True
    print("!! Ollama did not come up within 15 s.")
    return False


def ollama_models(base: str) -> list[str]:
    try:
        return sorted(m["name"] for m in _http_json(f"{base}/api/tags").get("models", []))
    except Exception:
        return []


def ollama_device(base: str, model: str) -> str:
    """Where the loaded model lives, from /api/ps (size vs size_vram)."""
    try:
        for m in _http_json(f"{base}/api/ps").get("models", []):
            if m.get("name") == model or m.get("model") == model:
                size, vram = m.get("size") or 0, m.get("size_vram") or 0
                if vram <= 0:
                    return "CPU"
                if size and vram >= size:
                    return "GPU"
                return f"GPU+CPU ({100 * vram / size:.0f}% on GPU)" if size else "GPU"
    except Exception:
        pass
    return "unknown"


def ollama_pull(model: str) -> bool:
    exe = shutil.which("ollama") or "ollama"
    print(f"Pulling {model} (this can take a while) ...")
    return subprocess.run([exe, "pull", model]).returncode == 0


# =============================================================================
# Backends: annotate(paper, model) -> flat dict (+ meta)
# =============================================================================

class SaiaBackend:
    """SAIA with an optional SERVER token plus per-request USER tokens.

    A token typed into the page wins over the server's. Each token gets its own
    OpenAI client and RateLimiter (SAIA's 10/min, 200/h limit is per key), keyed
    by a hash so the token itself is never used as a dict key, logged or stored
    in a job."""
    name = "saia"

    def __init__(self, token: str | None, endpoint: str, model: str,
                 max_tokens: int | None):
        self.server_token = token or None
        self.endpoint = endpoint
        self.model = model
        self.max_tokens = max_tokens
        self._clients: dict[str, tuple] = {}
        self._lock = threading.Lock()

    def _client(self, token: str | None):
        token = token or self.server_token
        if not token:
            raise PermissionError("no SAIA token: enter your own token on the page")
        key = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            if key not in self._clients:
                from openai import OpenAI
                self._clients[key] = (OpenAI(api_key=token, base_url=self.endpoint,
                                             timeout=300.0), al.RateLimiter())
            return self._clients[key]

    def models(self, token: str | None = None) -> list[str]:
        try:
            client, _ = self._client(token)
            return sorted(m.id for m in client.models.list().data)
        except Exception:
            return []

    def describe(self) -> str:
        return f"SAIA ({self.endpoint})"

    def annotate(self, paper: dict, model: str, system_prompt: str, template: str,
                 token: str | None = None) -> dict:
        try:
            client, rate = self._client(token)
            flat = al.classify_paper(client, paper, model, system_prompt, template,
                                     TEMPERATURE, SEED, TOP_P, rate,
                                     max_tokens=self.max_tokens)
        except PermissionError as e:
            return {"llm_error": str(e)}
        except SystemExit as e:  # classify_paper exits on a bad token
            return {"llm_error": str(e)}
        return {**flat, "_device": "SAIA (remote)"}


class OllamaBackend:
    name = "ollama"

    def __init__(self, base: str, model: str, max_tokens: int | None, force_cpu: bool,
                 num_ctx_max: int):
        self.base = base.rstrip("/")
        self.model = model
        self.max_tokens = max_tokens
        self.force_cpu = force_cpu
        self.num_ctx_max = num_ctx_max

    server_token = None

    def models(self, token: str | None = None) -> list[str]:
        return ollama_models(self.base) or [self.model]

    def describe(self) -> str:
        return f"Ollama ({self.base}{', CPU forced' if self.force_cpu else ''})"

    def num_ctx_for(self, system_prompt: str, user_prompt: str) -> int:
        # ~3 chars/token for German/English prose with markup; round up to 2k.
        # Room for the answer: reasoning models think before the JSON, so leave a lot.
        need = (len(system_prompt) + len(user_prompt)) // 3 + (self.max_tokens or 8192) + 512
        return min(self.num_ctx_max, max(8192, -(-need // 2048) * 2048))

    def annotate(self, paper: dict, model: str, system_prompt: str, template: str,
                 token: str | None = None) -> dict:
        user_prompt = al.fill_user_prompt(template, paper)
        num_ctx = self.num_ctx_for(system_prompt, user_prompt)
        options = {"temperature": TEMPERATURE, "seed": SEED, "top_p": TOP_P,
                   "num_ctx": num_ctx, "num_predict": self.max_tokens or -1}
        if self.force_cpu:
            options["num_gpu"] = 0
        payload = {"model": model, "stream": False, "format": "json",
                   "options": options,
                   "messages": [{"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_prompt}]}
        try:
            resp = _http_json(f"{self.base}/api/chat", payload, timeout=3600)
        except urllib.error.HTTPError as e:
            return {"llm_error": f"Ollama HTTP {e.code}: {e.read().decode(errors='replace')[:500]}"}
        except Exception as e:
            return {"llm_error": f"Ollama call failed: {e}"}
        raw = (resp.get("message") or {}).get("content", "")
        device = "CPU (forced)" if self.force_cpu else ollama_device(self.base, model)
        meta = {"_device": device, "_num_ctx": num_ctx,
                "_prompt_tokens": resp.get("prompt_eval_count"),
                "_truncated_prompt": (resp.get("prompt_eval_count") or 0) >= num_ctx - 8}
        if resp.get("done_reason") == "length":
            return {"llm_error": f"truncated (num_predict={self.max_tokens})",
                    "llm_raw_response": raw, **meta}
        try:
            parsed = al.extract_json_from_response(raw)
        except json.JSONDecodeError as e:
            return {"llm_error": f"JSON parse error: {e}", "llm_raw_response": raw, **meta}
        if not isinstance(parsed, dict):
            return {"llm_error": "answer is not a JSON object", "llm_raw_response": raw, **meta}
        return {**al.flatten_annotation(parsed), **meta}


# =============================================================================
# Jobs (one annotation at a time; the page polls /api/job/<id>)
# =============================================================================

JOB_TTL_S = 3600        # finished jobs (and their results) are forgotten after 1 h
MAX_OPEN_JOBS = 20      # queued + running, across all users


class App:
    def __init__(self, backend, max_text_chars: int, prompt_path: Path, workers: int = 1,
                 password: str | None = None):
        self.backend = backend
        self.max_text_chars = max_text_chars
        self.system_prompt, self.template = al.load_prompt_template(prompt_path)
        self.jobs: dict[str, dict] = {}
        self.slots = threading.Semaphore(max(1, workers))  # parallel LLM calls
        self.password = password or None
        self.workdir = Path(tempfile.mkdtemp(prefix="lni_webapp_"))

    def _expire(self) -> None:
        cutoff = time.time() - JOB_TTL_S
        for jid in [j for j, job in self.jobs.items() if job.get("finished", 1e18) < cutoff]:
            self.jobs.pop(jid, None)

    def open_jobs(self) -> int:
        return sum(1 for j in self.jobs.values() if j["status"] in ("queued", "running"))

    def schema_info(self) -> dict:
        dims = []
        for d in cat.DIMENSIONS:
            t = cat.TYPOLOGY[d]
            dims.append({"key": d, "label": t["label"], "question": t["question"],
                         "multi": t["multi"],
                         "categories": {k: v for k, v in t["examples"].items()
                                        if k not in t["deprecated"]}})
        return {"backend": self.backend.name, "backend_desc": self.backend.describe(),
                "model": self.backend.model, "models": self.backend.models(),
                "server_token": bool(self.backend.server_token),
                "max_text_chars": self.max_text_chars, "dimensions": dims,
                "rse_definition": cat.RSE_DEFINITION}

    def submit(self, filename: str, data: bytes, model: str, max_chars: int,
               token: str | None) -> str:
        self._expire()
        jid = uuid.uuid4().hex  # unguessable: the job id is the only key to a result
        self.jobs[jid] = {"id": jid, "filename": filename, "status": "queued",
                          "stage": "waiting for a free slot", "started": time.time(),
                          "model": model}
        # The token travels only as a thread argument - never into self.jobs.
        threading.Thread(target=self._run, args=(jid, data, model, max_chars, token),
                         daemon=True).start()
        return jid

    def _run(self, jid: str, data: bytes, model: str, max_chars: int,
             token: str | None = None) -> None:
        job = self.jobs[jid]
        try:
            folder = self.workdir / jid
            folder.mkdir(parents=True)
            safe = re.sub(r"[^\w.\- ]", "_", job["filename"]) or "paper.pdf"
            pdf = folder / (safe if safe.lower().endswith(".pdf") else safe + ".pdf")
            pdf.write_bytes(data)
            job.update(status="running", stage="extracting text from the PDF")
            paper = al.pdf_to_paper(pdf, self.workdir, max_chars)
            paper["id"] = Path(job["filename"]).stem
            job["paper"] = {k: paper.get(k) for k in ("title", "authors", "abstract")}
            job["paper"]["text_chars"] = len(paper.get("text") or "")
            if paper.get("extraction_failed") or not (paper.get("text") or "").strip():
                raise RuntimeError("no text could be extracted (scanned PDF without OCR?)")
            with self.slots:
                job.update(stage=f"annotating with {model}", llm_started=time.time())
                result = self.backend.annotate(paper, model, self.system_prompt,
                                               self.template, token=token)
            job["result"] = result
            job["status"] = "error" if result.get("llm_error") else "done"
            if result.get("llm_error"):
                job["error"] = result["llm_error"]
        except Exception as e:
            job.update(status="error", error=f"{type(e).__name__}: {e}")
            traceback.print_exc()
        finally:
            job["finished"] = time.time()
            shutil.rmtree(self.workdir / jid, ignore_errors=True)


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass  # the browser tab went away mid-reply; nothing to do

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _authorized(self) -> bool:
            """HTTP Basic auth when WEBAPP_PASSWORD is set (any user name).
            Answers 401 itself when the password is missing or wrong."""
            if not app.password:
                return True
            hdr = self.headers.get("Authorization", "")
            if hdr.startswith("Basic "):
                try:
                    _, _, given = base64.b64decode(hdr[6:]).decode("utf-8").partition(":")
                    if hmac.compare_digest(given.encode(), app.password.encode()):
                        return True
                except Exception:
                    pass
            body = b"password required"
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="RS annotator", charset="UTF-8"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return False

        def _user_token(self) -> str | None:
            tok = (self.headers.get("X-SAIA-Token") or "").strip()
            return tok or None

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/healthz":  # for Docker / the proxy; no auth, no secrets
                return self._send(200, b"ok", "text/plain")
            if not self._authorized():
                return
            if path == "/api/models":
                return self._json({"models": app.backend.models(self._user_token())})
            if path in ("/", "/index.html"):
                self._send(200, (STATIC_DIR / "index.html").read_bytes(),
                           "text/html; charset=utf-8")
            elif path == "/api/info":
                self._json(app.schema_info())
            elif path.startswith("/api/job/"):
                job = app.jobs.get(path.rsplit("/", 1)[-1])
                if job is None:
                    self._json({"error": "unknown job"}, 404)
                else:
                    now = job.get("finished") or time.time()
                    self._json({**job, "elapsed": now - job["started"]})
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self):
            url = urlparse(self.path)
            if not self._authorized():
                return
            if url.path != "/api/annotate":
                return self._json({"error": "not found"}, 404)
            token = self._user_token()
            if app.backend.name == "saia" and not (token or app.backend.server_token):
                return self._json({"error": "this server has no SAIA token: enter your "
                                            "own token at the top of the page"}, 400)
            if app.open_jobs() >= MAX_OPEN_JOBS:
                return self._json({"error": "server busy, try again in a few minutes"}, 429)
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_UPLOAD_BYTES:
                return self._json({"error": f"upload must be 1 B - {MAX_UPLOAD_BYTES >> 20} MB"}, 400)
            data = self.rfile.read(n)
            if not data.startswith(b"%PDF"):
                return self._json({"error": "this is not a PDF file"}, 400)
            q = parse_qs(url.query)
            name = unquote(q.get("filename", ["paper.pdf"])[0])[:200]
            model = (q.get("model", [""])[0] or app.backend.model).strip()
            try:
                max_chars = int(q.get("max_chars", [app.max_text_chars])[0])
            except ValueError:
                max_chars = app.max_text_chars
            self._json({"job": app.submit(name, data, model, max_chars, token)})

    return Handler


# =============================================================================

def read_secret(name: str) -> str | None:
    """A secret from <NAME>_FILE (Docker / compose secrets are files under
    /run/secrets), then /run/secrets/<name lowercase>, then the <NAME> env var.
    Files win: they do not show up in `docker inspect` or the process env."""
    candidates = [os.environ.get(f"{name}_FILE"), f"/run/secrets/{name.lower()}"]
    for path in filter(None, candidates):
        f = Path(path)
        if f.is_file():
            val = f.read_text(encoding="utf-8").strip()
            if val:
                return val
    val = (os.environ.get(name) or "").strip()
    return val if val and val != "<SAIA_TOKEN>" else None


def main() -> None:
    p = argparse.ArgumentParser(description="Upload a paper, get the RSE typology annotated.")
    p.add_argument("--backend", choices=["saia", "ollama"], default="saia")
    p.add_argument("--model", default=None,
                   help=f"model id (saia default {preflight.DEFAULT_MODEL}, "
                        f"ollama default {DEFAULT_OLLAMA_MODEL})")
    p.add_argument("--port", type=int, default=int(os.environ.get("WEBAPP_PORT", 8765)))
    p.add_argument("--host", default=os.environ.get("WEBAPP_HOST", "127.0.0.1"),
                   help="interface to listen on; 0.0.0.0 inside a container (default 127.0.0.1)")
    p.add_argument("--workers", type=int, default=int(os.environ.get("WEBAPP_WORKERS", 0)),
                   help="papers annotated in parallel (default: saia 4, ollama 1)")
    p.add_argument("--saia_endpoint", default=None)
    p.add_argument("--ollama_url", default=os.environ.get("OLLAMA_HOST_URL", DEFAULT_OLLAMA_URL))
    p.add_argument("--cpu", action="store_true", help="ollama: force CPU even if a GPU exists")
    p.add_argument("--num_ctx_max", type=int, default=32768,
                   help="ollama: upper bound for the context window (RAM/VRAM!)")
    p.add_argument("--max_text_chars", type=int, default=None,
                   help="paper body chars sent to the model; 0 = the whole paper "
                        "(default: saia 0, ollama 16000 - a local context window is small)")
    p.add_argument("--max_tokens", type=int, default=None,
                   help="cap on the answer length; default: no cap (reasoning models "
                        "spend thousands of tokens thinking before the JSON)")
    p.add_argument("--prompt_template", default=str(al.DEFAULT_PROMPT))
    p.add_argument("--no_browser", action="store_true")
    p.add_argument("--no_prompt", action="store_true",
                   help="never ask for a token on the console (servers, containers)")
    args = p.parse_args()

    password = read_secret("WEBAPP_PASSWORD")
    public = args.host not in ("127.0.0.1", "localhost", "::1")

    if args.backend == "saia":
        token = read_secret("SAIA_TOKEN") or read_secret("SAIA_API_KEY")
        if not token and not args.no_prompt and sys.stdin.isatty():
            import getpass
            token = getpass.getpass("SAIA token (input hidden; blank = every user enters "
                                    "their own on the page): ").strip() or None
        if public and token and not password:
            raise SystemExit(
                "Refusing to serve a SERVER SAIA token on a public interface without a "
                "password: anyone reaching the page could spend it. Set WEBAPP_PASSWORD "
                "(or WEBAPP_PASSWORD_FILE), or drop the server token so each user brings "
                "their own.")
        endpoint = (args.saia_endpoint or os.environ.get("SAIA_API_ENDPOINT")
                    or al.DEFAULT_SAIA_ENDPOINT)
        backend = SaiaBackend(token, endpoint, args.model or preflight.DEFAULT_MODEL,
                              args.max_tokens)
        max_chars = 0 if args.max_text_chars is None else args.max_text_chars
    else:
        base = args.ollama_url.rstrip("/")
        if not ensure_ollama_running(base):
            raise SystemExit(1)
        model = args.model or DEFAULT_OLLAMA_MODEL
        have = ollama_models(base)
        if model not in have and f"{model}:latest" not in have:
            print(f"Model '{model}' is not pulled yet (have: {', '.join(have) or 'none'}).")
            if not args.no_prompt and sys.stdin.isatty() and input("Pull it now? [Y/n] ").strip().lower() not in ("n", "no"):
                if not ollama_pull(model):
                    raise SystemExit("ollama pull failed.")
            else:
                raise SystemExit(f"Run:  ollama pull {model}")
        backend = OllamaBackend(base, model, args.max_tokens, args.cpu, args.num_ctx_max)
        max_chars = 16000 if args.max_text_chars is None else args.max_text_chars

    workers = args.workers or (4 if args.backend == "saia" else 1)
    app = App(backend, max_chars, Path(args.prompt_template), workers, password)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    shown = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{shown}:{args.port}/"
    print("\n================ lni_study paper annotator ================")
    print(f"  backend : {backend.describe()}")
    print(f"  model   : {backend.model}")
    if args.backend == "saia":
        print(f"  token   : {'server token + users may enter their own' if token else 'none - every user enters their own'}")
    print(f"  listen  : {args.host}:{args.port}  ({workers} parallel)"
          f"{'  password-protected' if password else ''}")
    print(f"  schema  : {len(cat.DIMENSIONS)} dimensions from prompts/category_schema.yaml")
    print(f"  open    : {url}")
    print("  stop    : Ctrl+C")
    print("===========================================================\n", flush=True)
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
        shutil.rmtree(app.workdir, ignore_errors=True)


if __name__ == "__main__":
    main()
