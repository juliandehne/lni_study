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
    name = "saia"

    def __init__(self, token: str, endpoint: str, model: str, max_tokens: int | None):
        from openai import OpenAI
        self.client = OpenAI(api_key=token, base_url=endpoint, timeout=300.0)
        self.endpoint = endpoint
        self.model = model
        self.max_tokens = max_tokens
        self.rate = al.RateLimiter()  # SAIA: 10/min, 200/h

    def models(self) -> list[str]:
        try:
            return sorted(m.id for m in self.client.models.list().data)
        except Exception:
            return [self.model]

    def describe(self) -> str:
        return f"SAIA ({self.endpoint})"

    def annotate(self, paper: dict, model: str, system_prompt: str, template: str) -> dict:
        try:
            flat = al.classify_paper(self.client, paper, model, system_prompt, template,
                                     TEMPERATURE, SEED, TOP_P, self.rate,
                                     max_tokens=self.max_tokens)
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

    def models(self) -> list[str]:
        return ollama_models(self.base) or [self.model]

    def describe(self) -> str:
        return f"Ollama ({self.base}{', CPU forced' if self.force_cpu else ''})"

    def num_ctx_for(self, system_prompt: str, user_prompt: str) -> int:
        # ~3 chars/token for German/English prose with markup; round up to 2k.
        # Room for the answer: reasoning models think before the JSON, so leave a lot.
        need = (len(system_prompt) + len(user_prompt)) // 3 + (self.max_tokens or 8192) + 512
        return min(self.num_ctx_max, max(8192, -(-need // 2048) * 2048))

    def annotate(self, paper: dict, model: str, system_prompt: str, template: str) -> dict:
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

class App:
    def __init__(self, backend, max_text_chars: int, prompt_path: Path):
        self.backend = backend
        self.max_text_chars = max_text_chars
        self.system_prompt, self.template = al.load_prompt_template(prompt_path)
        self.jobs: dict[str, dict] = {}
        self.run_lock = threading.Lock()  # serialise LLM calls
        self.workdir = Path(tempfile.mkdtemp(prefix="lni_webapp_"))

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
                "max_text_chars": self.max_text_chars, "dimensions": dims,
                "rse_definition": cat.RSE_DEFINITION}

    def submit(self, filename: str, data: bytes, model: str, max_chars: int) -> str:
        jid = uuid.uuid4().hex[:12]
        self.jobs[jid] = {"id": jid, "filename": filename, "status": "queued",
                          "stage": "waiting for the model", "started": time.time(),
                          "model": model}
        threading.Thread(target=self._run, args=(jid, data, model, max_chars),
                         daemon=True).start()
        return jid

    def _run(self, jid: str, data: bytes, model: str, max_chars: int) -> None:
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
            with self.run_lock:
                job.update(stage=f"annotating with {model}", llm_started=time.time())
                result = self.backend.annotate(paper, model, self.system_prompt, self.template)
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

        def do_GET(self):
            path = urlparse(self.path).path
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
            if url.path != "/api/annotate":
                return self._json({"error": "not found"}, 404)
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
            self._json({"job": app.submit(name, data, model, max_chars)})

    return Handler


# =============================================================================

def main() -> None:
    p = argparse.ArgumentParser(description="Upload a paper, get the RSE typology annotated.")
    p.add_argument("--backend", choices=["saia", "ollama"], default="saia")
    p.add_argument("--model", default=None,
                   help=f"model id (saia default {preflight.DEFAULT_MODEL}, "
                        f"ollama default {DEFAULT_OLLAMA_MODEL})")
    p.add_argument("--port", type=int, default=8765)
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
    args = p.parse_args()

    if args.backend == "saia":
        token = (os.environ.get("SAIA_TOKEN") or os.environ.get("SAIA_API_KEY") or "").strip()
        if not token or token == "<SAIA_TOKEN>":
            import getpass
            token = getpass.getpass("SAIA token (input hidden): ").strip()
            if not token:
                raise SystemExit("No SAIA token; use --backend ollama for a local model.")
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
            if sys.stdin.isatty() and input("Pull it now? [Y/n] ").strip().lower() not in ("n", "no"):
                if not ollama_pull(model):
                    raise SystemExit("ollama pull failed.")
            else:
                raise SystemExit(f"Run:  ollama pull {model}")
        backend = OllamaBackend(base, model, args.max_tokens, args.cpu, args.num_ctx_max)
        max_chars = 16000 if args.max_text_chars is None else args.max_text_chars

    app = App(backend, max_chars, Path(args.prompt_template))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(app))
    url = f"http://127.0.0.1:{args.port}/"
    print("\n================ lni_study paper annotator ================")
    print(f"  backend : {backend.describe()}")
    print(f"  model   : {backend.model}")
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
