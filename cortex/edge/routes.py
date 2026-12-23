"""FastAPI application and HTTP route handlers for the Pi Edge Router (`cortex.edge.app`)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import unquote

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from cortex.edge import forwarding, triage, wol
from cortex.edge import state as edge_state

logger = edge_state.logger
_SSE_CONTROL_SUBPATHS = frozenset({"events", "swarm/events"})
_MAX_CONTROL_PROXY_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB ceiling prevents Pi OOM DoS


def _is_safe_relative_subpath(subpath: str, *, allow_empty: bool = False) -> bool:
    """Reject URL-encoded path traversal (`%2e%2e`), backslashes, null/control bytes, and query/fragment smuggling."""
    raw = subpath or ""
    if not raw.strip():
        return allow_empty
    decoded = unquote(unquote(raw))
    if any(ch in decoded for ch in ("\x00", "\\", "\r", "\n", "?", "#")) or "//" in decoded:
        return False
    clean = decoded.strip("/")
    if not clean:
        return allow_empty
    parts = clean.split("/")
    return not any(p in (".", "..") for p in parts)


def _is_allowed_human_subpath(subpath: str, *, method: str = "GET") -> bool:
    from cortex.nerves.human_adapter import is_allowed_human_subpath

    return is_allowed_human_subpath(subpath, method=method)


def _verify_relay_auth(request: Request) -> bool:
    """Authenticate internal Desktop -> Pi relay requests using HUMAN_BUS_TOKEN or WAKER_TOKEN."""
    provided = (
        request.headers.get("x-human-bus-token", "").strip()
        or request.headers.get("x-auth-token", "").strip()
    )
    if not provided:
        return False
    candidates = [
        os.getenv("HUMAN_BUS_TOKEN", "").strip() or edge_state.HUMAN_BUS_TOKEN,
        os.getenv("WAKER_TOKEN", "").strip() or edge_state.WAKER_TOKEN,
    ]
    return any(tok and hmac.compare_digest(provided, tok) for tok in candidates)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Manage the router HTTP client and background Desktop health monitor."""
    edge_state.http_client = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))
    logger.info("Router HTTP client initialized.")
    monitor_task = asyncio.create_task(wol._desktop_health_monitor())
    yield
    monitor_task.cancel()
    await edge_state.http_client.aclose()
    logger.info("Router HTTP client closed.")


async def dashboard_desktop_fallback(subpath: str = ""):
    """If dashboard/dist is not built on the Pi, proxy /dashboard transparently from Desktop."""
    if not _is_safe_relative_subpath(subpath, allow_empty=True):
        return JSONResponse(status_code=400, content={"error": "Invalid path."})
    if edge_state.http_client is None:
        return JSONResponse(status_code=503, content={"error": "Router not ready."})
    target = f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/dashboard/{subpath}"
    try:
        resp = await edge_state.http_client.get(target, timeout=10.0)
        return Response(
            content=resp.content,
            status_code=resp.status_code,
            media_type=resp.headers.get("content-type", "text/html"),
        )
    except (httpx.HTTPError, OSError):
        if not subpath:
            html = (
                "<!doctype html><html><head><meta charset='UTF-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1.0'>"
                "<title>br.ai.n Dashboard - Desktop Offline</title></head>"
                "<body style='font-family:system-ui,-apple-system,sans-serif;background:#020617;color:#e2e8f0;margin:0;padding:1.25rem'>"
                "<div style='max-width:480px;margin:2rem auto;background:#0f172a;border:1px solid #1e293b;border-radius:12px;padding:1.5rem'>"
                "<h2 style='margin-top:0;font-size:1.25rem'>br.ai.n Dashboard - Desktop Offline</h2>"
                "<p style='color:#cbd5e1;font-size:0.95rem;line-height:1.5'>The Dashboard is not built locally on this Pi and the Desktop PC is currently asleep.</p>"
                "<button onclick=\"fetch('/wake-desktop').then(r=>r.json()).then(d=>{document.getElementById('s').textContent=d.message||'Waking...';setTimeout(()=>location.reload(),8000)})\" "
                "style='width:100%;background:#0891b2;color:#fff;border:0;padding:12px 16px;border-radius:8px;cursor:pointer;font-weight:600;font-size:0.95rem'>"
                "Wake Desktop PC</button>"
                "<p id='s' style='color:#94a3b8;margin-top:1rem;font-size:0.9rem'></p>"
                "<p style='color:#64748b;font-size:0.8rem;line-height:1.5;word-break:break-word'>Tip: Run <code>cd dashboard &amp;&amp; npm install &amp;&amp; npm run build</code> on the Pi so the full Dashboard stays available even while Desktop sleeps.</p>"
                "</div></body></html>"
            )
            return Response(content=html, status_code=503, media_type="text/html")
        return JSONResponse(
            status_code=503,
            content={"error": "Dashboard not built locally on Pi and Desktop is offline. Run `cd dashboard && npm run build` on Pi."},
        )


async def list_models(request: Request):
    """Return Bob plus all Desktop models (or cached models while Desktop is asleep)."""
    is_tags = "tags" in str(request.url)
    now_ts = int(time.time())

    models = await wol._refresh_desktop_models_cache()
    if not models:
        models = edge_state._load_cached_models()
    if not models:
        models = [
            {
                "name": "Bob",
                "model": "Bob",
                "modified_at": "2026-12-18T00:00:00Z",
                "size": 0,
                "digest": "bob-identity",
                "details": {"family": "orchestrator", "parameter_size": "Router+Expert", "quantization_level": "Dynamic"},
            }
        ]

    if is_tags:
        return JSONResponse(content={"models": models})

    oai_data = [
        {"id": m.get("name") or m.get("model") or "Bob", "object": "model", "created": now_ts, "owned_by": "br.ai.n"}
        for m in models
    ]
    return JSONResponse(content={"object": "list", "data": oai_data})


async def show_model(request: Request):
    """Proxy model metadata from the Desktop orchestrator, with offline fallback when asleep."""
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "JSON body must be an object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})
    requested = (body.get("name") or body.get("model") or "Bob").strip()

    if await wol.is_desktop_online():
        try:
            resp = await edge_state.http_client.post(f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/api/show", json=body, timeout=5.0)
            if resp.status_code == 200:
                return JSONResponse(content=resp.json())
        except (httpx.HTTPError, OSError, ValueError):
            pass

    is_vision = "vision" in requested.lower()
    caps = ["completion", "tools", *(["vision"] if is_vision else [])]
    return JSONResponse(
        content={
            "modelfile": "# Managed by br.ai.n Router Node",
            "parameters": "num_ctx 102400",
            "details": {"family": "orchestrator", "parameter_size": "Router+Expert", "quantization_level": "Dynamic"},
            "model_info": {"general.architecture": "qwen4_moe", "llama.context_length": 102400},
            "capabilities": caps,
        }
    )


async def health_check():
    """Health endpoint showing router status and desktop reachability."""
    desktop_status = await wol.is_desktop_online()
    return JSONResponse(
        content={
            "node": "router",
            "status": "ok",
            "router_model": edge_state.ROUTER_MODEL,
            "desktop_online": desktop_status,
            "desktop_url": edge_state.DESKTOP_ORCHESTRATOR_URL,
        }
    )


async def control_status():
    """Unified Online/Busy/Offline badge status served by the always-on Pi Router."""
    waking = edge_state._wake_lock is not None and edge_state._wake_lock.locked()
    if waking:
        return JSONResponse(
            content={
                "node": "router",
                "desktop_status": "waking",
                "desktop_online": False,
                "busy": True,
                "desktop_url": edge_state.DESKTOP_ORCHESTRATOR_URL,
            }
        )

    if edge_state.http_client is not None:
        try:
            resp = await edge_state.http_client.get(
                f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/api/v1/control/status",
                timeout=2.5,
            )
            if resp.status_code == 200:
                desktop_data = resp.json()
                return JSONResponse(
                    content={
                        "node": "router",
                        "desktop_status": desktop_data.get("status", "online_idle"),
                        "desktop_online": True,
                        "busy": bool(desktop_data.get("busy", False)),
                        "desktop": desktop_data,
                        "desktop_url": edge_state.DESKTOP_ORCHESTRATOR_URL,
                    }
                )
        except (httpx.HTTPError, OSError, ValueError):
            pass

    cached = edge_state._load_cached_sync_snapshot()
    return JSONResponse(
        content={
            "node": "router",
            "desktop_status": "offline",
            "desktop_online": False,
            "busy": False,
            "last_synced_at": cached.get("synced_at"),
            "desktop_url": edge_state.DESKTOP_ORCHESTRATOR_URL,
        }
    )


async def relay_telegram_notification(request: Request):
    """Authenticated relay letting Desktop compute nodes push Telegram alerts using the Pi's `.env`."""
    from cortex.nerves.human_adapter import MAX_TELEGRAM_AUDIO_B64_CHARS

    if not _verify_relay_auth(request):
        return JSONResponse(status_code=401, content={"ok": False, "error": "Unauthorized relay token."})
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid JSON body."})

    from cortex.nerves.telegram_bot import send_telegram_notification

    text = str(body.get("text", "")).strip()
    audio_b64 = str(body.get("audio_b64", "")).strip()
    if len(audio_b64) > MAX_TELEGRAM_AUDIO_B64_CHARS:
        return JSONResponse(status_code=413, content={"ok": False, "error": "audio_b64 exceeds 10 MiB limit."})
    audio_bytes: bytes | None = None
    if audio_b64:
        try:
            audio_bytes = base64.b64decode(audio_b64, validate=True)
        except (ValueError, binascii.Error, TypeError):
            return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid base64 audio_b64."})

    res = await send_telegram_notification(
        text=text,
        audio_bytes=audio_bytes,
        voice_filename=str(body.get("voice_filename", "hu_ma_n.ogg")),
        http_client=edge_state.http_client,
    )
    return JSONResponse(status_code=200 if res.get("ok") else 400, content=res)


async def control_human_proxy(subpath: str, request: Request):
    """24/7 proxy from Dashboard/Telegram to the local `hu.ma.n` Hub (with Desktop fallback)."""
    from cortex.nerves.human_adapter import MAX_HUMAN_PROXY_BODY_BYTES
    from cortex.prefrontal.secrets import redact_secrets_in_text

    if not _is_allowed_human_subpath(subpath, method=request.method):
        return JSONResponse(status_code=400, content={"error": "Disallowed hu.ma.n subpath."})
    clean_sub = subpath.strip("/")
    if edge_state.http_client is None:
        return JSONResponse(status_code=503, content={"error": "Router HTTP client not initialized."})

    qs = f"?{request.url.query}" if request.url.query else ""
    body_json = None
    if request.method in ("POST", "PUT"):
        try:
            raw_bytes = await request.body()
            if len(raw_bytes) > MAX_HUMAN_PROXY_BODY_BYTES:
                return JSONResponse(status_code=413, content={"error": "Proxy request body exceeds 256 KiB limit."})
            body_json = json.loads(raw_bytes) if raw_bytes else {}
        except (ValueError, UnicodeDecodeError):
            return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    hub_url = (os.getenv("HUMAN_BODY_URL", "").strip() or edge_state.HUMAN_BODY_URL).rstrip("/")
    target = f"{hub_url}/{clean_sub}{qs}"
    try:
        if body_json is not None:
            resp = await edge_state.http_client.request(
                request.method, target, json=body_json, headers=edge_state._human_headers(), timeout=10.0
            )
        else:
            resp = await edge_state.http_client.request(
                request.method, target, headers=edge_state._human_headers(), timeout=10.0
            )
        ctype = resp.headers.get("content-type", "application/json")
        if "application/json" in ctype:
            return JSONResponse(status_code=resp.status_code, content=resp.json())
        return Response(content=resp.content, status_code=resp.status_code, media_type=ctype)
    except (httpx.HTTPError, OSError, ValueError):
        desktop_target = f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/api/v1/control/human/{clean_sub}{qs}"
        try:
            if body_json is not None:
                dresp = await edge_state.http_client.request(request.method, desktop_target, json=body_json, timeout=10.0)
            else:
                dresp = await edge_state.http_client.request(request.method, desktop_target, timeout=10.0)
            ctype = dresp.headers.get("content-type", "application/json")
            if "application/json" in ctype:
                return JSONResponse(status_code=dresp.status_code, content=dresp.json())
            return Response(content=dresp.content, status_code=dresp.status_code, media_type=ctype)
        except (httpx.HTTPError, OSError, ValueError) as exc:
            return JSONResponse(
                status_code=503,
                content={"error": redact_secrets_in_text(f"hu.ma.n Body unreachable at {hub_url} and Desktop fallback failed: {exc}")},
            )


async def control_universal_proxy(subpath: str, request: Request):
    """Universal transparent proxy for all `/api/v1/control/*` REST & SSE endpoints to Desktop."""
    from cortex.prefrontal.secrets import redact_secrets_in_text

    if not _is_safe_relative_subpath(subpath, allow_empty=False):
        return JSONResponse(status_code=400, content={"error": "Invalid control subpath."})
    clean_sub = subpath.strip("/")
    if edge_state.http_client is None:
        return JSONResponse(status_code=503, content={"error": "Router HTTP client not initialized."})

    qs = f"?{request.url.query}" if request.url.query else ""
    target = f"{edge_state.DESKTOP_ORCHESTRATOR_URL}/api/v1/control/{clean_sub}{qs}"

    accept_hdr = request.headers.get("accept", "").lower()
    if request.method == "GET" and (clean_sub in _SSE_CONTROL_SUBPATHS or "text/event-stream" in accept_hdr):
        async def _relay_sse():
            try:
                async with edge_state.http_client.stream("GET", target, timeout=None) as resp:
                    async for chunk in resp.aiter_bytes():
                        if await request.is_disconnected():
                            break
                        yield chunk
            except (httpx.HTTPError, OSError, asyncio.CancelledError):
                pass

        return StreamingResponse(
            _relay_sse(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    body = None
    if request.method in ("POST", "PUT", "PATCH"):
        try:
            raw_bytes = await request.body()
            if len(raw_bytes) > _MAX_CONTROL_PROXY_BODY_BYTES:
                return JSONResponse(status_code=413, content={"error": "Control proxy request body exceeds 2 MiB limit."})
            body = json.loads(raw_bytes) if raw_bytes else {}
        except (ValueError, UnicodeDecodeError):
            return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    timeout = 300.0 if (clean_sub.startswith(("owui/", "projects/")) or clean_sub == "escalate") else 30.0
    try:
        if body is not None:
            resp = await edge_state.http_client.request(request.method, target, json=body, timeout=timeout)
        else:
            resp = await edge_state.http_client.request(request.method, target, timeout=timeout)
        ctype = resp.headers.get("content-type", "application/json")
        if "application/json" in ctype:
            return JSONResponse(status_code=resp.status_code, content=resp.json())
        return Response(content=resp.content, status_code=resp.status_code, media_type=ctype)
    except (httpx.HTTPError, OSError, ValueError) as e:
        if clean_sub == "config" and request.method == "GET":
            cached = edge_state._load_cached_sync_snapshot()
            if cached.get("config"):
                return JSONResponse(content=cached["config"])
        return JSONResponse(status_code=503, content={"error": redact_secrets_in_text(f"Desktop unreachable: {e}")})


async def wake_desktop_endpoint():
    """Manual endpoint to wake the desktop and start AI services."""
    success = await wol.ensure_desktop_ready()
    if success:
        return JSONResponse(content={"status": "success", "message": "Desktop is online and ready."})
    return JSONResponse(
        status_code=503,
        content={"status": "failed", "message": "Desktop did not respond. Check WoL and SSH configuration."},
    )


async def route_request(request: Request):
    """Main entry point for all AI chat requests (fast classify -> warm bypass -> Pi LLM triage)."""
    try:
        body = await request.json()
        if not isinstance(body, dict):
            return JSONResponse(status_code=400, content={"error": "JSON body must be an object."})
    except (ValueError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "Invalid JSON body."})

    requested_model = (body.get("model") or "Bob").strip()
    is_explicit_desktop_model = not triage._is_bob_auto(requested_model)
    messages = body.get("messages", [])
    is_streaming = body.get("stream", True)
    path = str(request.url.path)
    is_native = "/api/chat" in path

    classification = triage._classify_request(messages)
    logger.info("Request classified as: %s (model=%s)", classification, requested_model)

    if classification == "background":
        return await forwarding._handle_locally(body, path, is_native, is_streaming, keep_alive="1m")

    if is_explicit_desktop_model:
        logger.info("Explicit Desktop model selected in dropdown ('%s') -> forwarding to Desktop.", requested_model)
        edge_state._set_expert_warm()
        return await forwarding._forward_to_desktop(body, path, is_native, is_streaming)

    if classification == "desktop":
        edge_state._set_expert_warm()
        return await forwarding._forward_to_desktop(body, path, is_native, is_streaming)

    if classification == "local":
        return await forwarding._handle_locally(body, path, is_native, is_streaming, keep_alive="5m")

    if edge_state._is_expert_warm():
        logger.info("Expert is warm - forwarding directly to desktop (skipping triage).")
        return await forwarding._forward_to_desktop(body, path, is_native, is_streaming)

    analysis = await triage.analyze_request(messages)
    logger.info("Triage result: complexity=%s, coding=%s", analysis["complexity"], analysis["is_coding"])

    if analysis.get("complexity", 1) > edge_state.COMPLEXITY_THRESHOLD:
        logger.info("Complexity %s > %s: Forwarding to desktop expert.", analysis["complexity"], edge_state.COMPLEXITY_THRESHOLD)
        edge_state._set_expert_warm()
        return await forwarding._forward_to_desktop(body, path, is_native, is_streaming)

    keep_alive = "5m" if analysis.get("followups") else "2m"
    return await forwarding._handle_locally(body, path, is_native, is_streaming, keep_alive=keep_alive)


def create_app() -> FastAPI:
    """Create the Pi Edge Router FastAPI application."""
    router_app = FastAPI(title="Bob: Router Node (Raspberry Pi)", lifespan=lifespan)
    try:
        from cortex.prefrontal.http_guard import install_http_security_guard

        install_http_security_guard(router_app)
    except ImportError:
        pass

    dashboard_dist = os.path.join(edge_state.REPO_ROOT, "dashboard", "dist")
    if os.path.isdir(dashboard_dist):
        router_app.mount("/dashboard", StaticFiles(directory=dashboard_dist, html=True), name="dashboard")
    else:
        router_app.add_api_route("/dashboard", dashboard_desktop_fallback, methods=["GET"])
        router_app.add_api_route("/dashboard/{subpath:path}", dashboard_desktop_fallback, methods=["GET"])

    router_app.add_api_route("/api/tags", list_models, methods=["GET"])
    router_app.add_api_route("/v1/models", list_models, methods=["GET"])
    router_app.add_api_route("/api/show", show_model, methods=["POST"])
    router_app.add_api_route("/health", health_check, methods=["GET"])
    router_app.add_api_route("/api/v1/control/status", control_status, methods=["GET"])
    router_app.add_api_route("/api/v1/relay/telegram", relay_telegram_notification, methods=["POST"])
    router_app.add_api_route(
        "/api/v1/control/human/{subpath:path}",
        control_human_proxy,
        methods=["GET", "POST", "PUT", "DELETE"],
        include_in_schema=False,
    )
    router_app.add_api_route(
        "/api/v1/control/{subpath:path}",
        control_universal_proxy,
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        include_in_schema=False,
    )
    router_app.add_api_route("/wake-desktop", wake_desktop_endpoint, methods=["GET"])
    router_app.add_api_route("/api/chat", route_request, methods=["POST"])
    router_app.add_api_route("/v1/chat/completions", route_request, methods=["POST"])
    return router_app


app = create_app()
