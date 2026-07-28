#!/usr/bin/env python3
"""Multi-provider FREE-tier LLM pacer (localhost proxy).

Sits between an OpenAI-compatible client and several free upstreams
(Google AI Studio / Gemma 4, Cloudflare Workers AI). Enforces per-model
token buckets a few % under each provider's FREE-plan caps (loaded from
free_caps.json, regenerated daily by update_free_caps.py). Returns 429 +
x-ratelimit-* headers so the client backs off cleanly instead of tripping
the upstream 429.

Groq is intentionally EXCLUDED: its free-tier TPM (~6-8K) is smaller than a
full agent system prompt, causing 413 before the pacer even matters.

Auth-agnostic: forwards whatever Authorization bearer the client sends.
Hot-reloads free_caps.json on mtime change (no restart when caps update).

Env:
  FREE_PACER_LISTEN   default 127.0.0.1:8812
  FREE_PACER_CAPS     default ~/free-pacer/free_caps.json
  FREE_PACER_WINDOW   default 60  (seconds per rolling RPM window)
"""
from __future__ import annotations
import json, logging, os, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import request as urlreq, error as urlerr

LOG_PATH = os.path.expanduser("~/.hermes/logs/free_pacer.log")
os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
logging.basicConfig(level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG_PATH), logging.StreamHandler()])
log = logging.getLogger("free_pacer")

LISTEN = os.getenv("FREE_PACER_LISTEN", "127.0.0.1:8812")
HOST, PORT = LISTEN.split(":"); PORT = int(PORT)
CAPS_PATH = os.path.expanduser(os.getenv("FREE_PACER_CAPS", "~/free-pacer/free_caps.json"))
WINDOW = float(os.getenv("FREE_PACER_WINDOW", "60"))
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

_lock = threading.Lock()
_caps = {}        # {provider: {model: {rpm, rpd, tpm}}}
_caps_mtime = 0.0
_state = {}       # {provider: {model: bucket}}


def _load_caps():
    global _caps, _caps_mtime
    try:
        m = os.path.getmtime(CAPS_PATH)
        if m == _caps_mtime:
            return
        with open(CAPS_PATH) as f:
            _caps = json.load(f).get("caps_97pct", {})
        _caps_mtime = m
        n = sum(len(v) for v in _caps.values())
        log.info("loaded caps for %d models across %d providers", n, len(_caps))
    except Exception as e:
        log.error("cap load failed: %s (keeping %d)", e, len(_caps))


def _upstream_for(provider):
    # Resolve the real base_url for a provider tag in the request path.
    # Client calls: /v1/<provider>... e.g. POST /v1/cf/workers-ai/v1/chat/completions
    table = {
        "google": "https://generativelanguage.googleapis.com/v1beta/openai",
        "cf": "https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1",
    }
    return table.get(provider)


def _bucket(provider, model):
    caps = _caps.get(provider, {}).get(model)
    if caps is None:
        return None, None
    now = time.monotonic()
    st = _state.setdefault(provider, {}).get(model)
    if st is None:
        st = {"rpm_t": float(caps["rpm"] or 0), "tpm_t": float(caps["tpm"] or 0),
              "rpd_used": 0, "rpd_day": time.strftime("%Y%m%d"), "last": now}
        _state[provider][model] = st
    dt = now - st["last"]
    if caps["rpm"]:
        st["rpm_t"] = min(float(caps["rpm"]), st["rpm_t"] + dt * (caps["rpm"] / WINDOW))
    if caps["tpm"]:
        st["tpm_t"] = min(float(caps["tpm"]), st["tpm_t"] + dt * (caps["tpm"] / WINDOW))
    st["last"] = now
    today = time.strftime("%Y%m%d")
    if st["rpd_day"] != today:
        st["rpd_day"] = today; st["rpd_used"] = 0
    return st, caps


def _est_tokens(body):
    try:
        d = json.loads(body or b"{}")
        mt = int(d.get("max_tokens") or d.get("max_completion_tokens") or 0)
    except Exception:
        mt = 0
    return max(1, len(body or b"") // 4) + mt


def _model_of(body):
    try:
        return json.loads(body or b"{}").get("model")
    except Exception:
        return None


def _429(bucket, retry, limit, remaining):
    hdr = {"retry-after": str(int(retry)),
           f"x-ratelimit-limit-{bucket}": str(int(limit)),
           f"x-ratelimit-remaining-{bucket}": str(int(max(0, remaining))),
           f"x-ratelimit-reset-{bucket}": str(int(retry))}
    return 429, hdr, f"free-pacer client-side limit ({bucket}): retry {int(retry)}s".encode()


def _forward(method, url, headers, body):
    h = {k: v for k, v in headers.items() if k.lower() not in ("host", "content-length")}
    h.setdefault("User-Agent", UA)
    req = urlreq.Request(url, data=body if body else None, headers=h, method=method)
    try:
        with urlreq.urlopen(req, timeout=300) as r:
            rh = {k: v for k, v in r.headers.items()
                  if k.lower() not in ("content-encoding", "transfer-encoding", "content-length")}
            return r.status, rh, r.read()
    except urlerr.HTTPError as e:
        rh = {k: v for k, v in e.headers.items()
              if k.lower() not in ("content-encoding", "transfer-encoding", "content-length")}
        return e.code, rh, e.read()
    except Exception as e:
        log.error("upstream error: %s", e)
        return 502, {"content-type": "text/plain"}, f"pacer upstream error: {e}".encode()


def handle(method, path, headers, body):
    _load_caps()
    # path shape: /v1/<provider>/<rest...>
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2 or parts[0] != "v1" or not path.rstrip("/").endswith("completions"):
        return _forward(method, _first_upstream(parts, headers, body), headers, body)
    provider, rest = parts[1], "/".join(parts[2:])
    base = _upstream_for(provider)
    if not base:
        return 400, {"content-type": "text/plain"}, f"unknown pacer provider: {provider}".encode()
    model = _model_of(body)
    est = _est_tokens(body)
    with _lock:
        st, caps = _bucket(provider, model)
        if st is not None:
            if caps.get("rpd") and st["rpd_used"] >= caps["rpd"]:
                log.warning("[%s/%s] RPD cap %s reached", provider, model, caps["rpd"])
                return _429("requests", 3600, caps["rpd"], 0)
            if caps.get("rpm") and st["rpm_t"] < 1:
                wait = max(1.0, (1 - st["rpm_t"]) / (caps["rpm"] / WINDOW))
                return _429("requests", wait, caps["rpm"], st["rpm_t"])
            if caps.get("tpm") and st["tpm_t"] < est:
                wait = max(1.0, (est - st["tpm_t"]) / (caps["tpm"] / WINDOW))
                return _429("tokens", wait, caps["tpm"], st["tpm_t"] - est)
            if caps.get("rpm"): st["rpm_t"] -= 1
            if caps.get("tpm"): st["tpm_t"] -= est
            st["rpd_used"] += 1
        else:
            log.info("[%s/%s] no caps entry — forwarding unmetered", provider, model)
    up = base.rstrip("/") + "/" + rest if rest else base
    status, rh, rb = _forward(method, up, headers, body)
    if st is not None:
        log.info("[%s/%s] -> %d (rpm_left=%.1f tpm_left=%.0f rpd_used=%d)",
                 provider, model, status, st["rpm_t"], st["tpm_t"], st["rpd_used"])
    return status, rh, rb


def _first_upstream(parts, headers, body):
    # Best-effort for non-completions path probing
    return "http://127.0.0.1/"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _run(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(n) if n else b""
        hdrs = {k: v for k, v in self.headers.items()}
        status, rh, rb = handle(self.command, self.path, hdrs, body)
        self.send_response(status)
        for k, v in rh.items():
            if k.lower() in ("transfer-encoding", "content-length"):
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(rb)))
        self.end_headers()
        if rb:
            self.wfile.write(rb)
    def do_POST(self): self._run()
    def do_GET(self): self._run()
    def log_message(self, *a): pass


def main():
    _load_caps()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    log.info("free pacer up: listen=%s providers=%d", LISTEN, len(_caps))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
