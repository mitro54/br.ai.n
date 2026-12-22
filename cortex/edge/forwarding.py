"""Local Ollama streaming, Pi paid-cloud dispatch, wake policy gating, and Desktop forwarding."""

from __future__ import annotations

import json
import os

import httpx
from fastapi.responses import JSONResponse, StreamingResponse

from cortex.edge import state as edge_state
from cortex.edge import triage, wol
from cortex.prefrontal.secrets import redact_secrets_in_text

logger = edge_state.logger


async def _proxy_stream_local(url: str, body: dict, is_native: bool):
    """Stream proxy to local Ollama on the Pi, rewriting the model name to 'Bob'."""
    try:
        async with edge_state.http_client.stream("POST", url, json=body, timeout=600.0) as resp:
            if resp.status_code != 200:
                error_body = ""
                async for chunk in resp.aiter_bytes():
                    error_body += chunk.decode("utf-8", errors="ignore")
                logger.error("Local inference error (%s): %s", resp.status_code, redact_secrets_in_text(error_body[:300]))
                yield triage._error_chunk(redact_secrets_in_text(error_body[:200]), is_native)
                return

            async for line in resp.aiter_lines():
                if not line:
                    continue

                if is_native:
                    try:
                        data = json.loads(line)
                        data["model"] = "Bob"
                        yield f"{json.dumps(data)}\n".encode()
                    except json.JSONDecodeError:
                        yield f"{line}\n".encode()
                else:
                    if not line.startswith("data: "):
                        continue
                    if line == "data: [DONE]":
                        yield b"data: [DONE]\n\n"
                        continue
                    try:
                        data = json.loads(line[6:])
                        data["model"] = "Bob"
                        if "id" in data:
                            data["id"] = "chatcmpl-Bob"
                        yield f"data: {json.dumps(data)}\n\n".encode()
                    except json.JSONDecodeError:
                        yield f"{line}\n\n".encode()
    except Exception as e:  # noqa: BLE001
        safe_err = redact_secrets_in_text(str(e))
        logger.error("Local stream error: %s", safe_err)
        yield triage._error_chunk(safe_err, is_native)


async def _proxy_stream_desktop(url: str, body: dict, is_native: bool, headers: dict):
    """Transparent byte-passthrough stream proxy to the desktop orchestrator."""
    try:
        async with edge_state.http_client.stream("POST", url, json=body, headers=headers, timeout=600.0) as resp:
            if resp.status_code != 200:
                error_body = ""
                async for chunk in resp.aiter_bytes():
                    error_body += chunk.decode("utf-8", errors="ignore")
                safe_body = redact_secrets_in_text(error_body[:300])
                logger.error("Desktop inference error (%s): %s", resp.status_code, safe_body)
                yield triage._error_chunk(f"Desktop error: {safe_body[:200]}", is_native)
                return

            async for chunk in resp.aiter_bytes():
                yield chunk
    except httpx.ConnectError:
        logger.error("Desktop connection refused - orchestrator may not be running.")
        yield triage._error_chunk("Desktop orchestrator is not responding. It may still be starting up.", is_native)
    except Exception as e:  # noqa: BLE001
        safe_err = redact_secrets_in_text(str(e))
        logger.error("Desktop stream error: %s", safe_err)
        yield triage._error_chunk(f"Desktop unreachable: {safe_err}", is_native)


async def _handle_locally(
    body: dict,
    path: str,
    is_native: bool,
    is_streaming: bool,
    keep_alive: str = "5m",
):
    """Handle a request using the local Ollama model on the Pi."""
    body["model"] = edge_state.ROUTER_MODEL
    body["keep_alive"] = keep_alive

    options = body.get("options", {})
    options["num_ctx"] = edge_state.ROUTER_CTX
    body["options"] = options

    target_url = f"{edge_state.ROUTER_OLLAMA_URL}{'/api/chat' if is_native else '/v1/chat/completions'}"
    logger.info("Handling locally with %s (ctx: %s, keep_alive: %s)", edge_state.ROUTER_MODEL, edge_state.ROUTER_CTX, keep_alive)

    if not is_streaming:
        try:
            resp = await edge_state.http_client.post(target_url, json=body, timeout=120.0)
            if resp.status_code != 200:
                return JSONResponse(status_code=resp.status_code, content={"error": "Local inference failed."})
            data = resp.json()
            data["model"] = "Bob"
            if "id" in data:
                data["id"] = "chatcmpl-Bob"
            return JSONResponse(content=data)
        except Exception as e:  # noqa: BLE001
            safe_err = redact_secrets_in_text(str(e))
            logger.error("Local inference failed: %s", safe_err)
            return JSONResponse(status_code=500, content={"error": safe_err})

    return StreamingResponse(
        _proxy_stream_local(target_url, body, is_native),
        media_type="application/x-ndjson" if is_native else "text/event-stream",
    )


async def _try_paid_model_on_pi(
    body: dict,
    requested_model: str,
    is_streaming: bool,
    is_native: bool,
    *,
    force_provider: str | None = None,
    force_model: str | None = None,
):
    """Execute a paid cloud LLM call directly from the always-on Pi (zero GPU needed)."""
    try:
        from cortex.synapses.paid import (
            PaidProviderError,
            call_paid_chat,
            resolve_active_paid_provider,
        )
    except ImportError:
        return None

    provider_name = force_provider
    model_id = force_model
    if not provider_name:
        resolved = resolve_active_paid_provider()
        if resolved is None:
            return None
        provider_name, _pcfg = resolved

    messages = body.get("messages") or []
    try:
        oai_data = await call_paid_chat(
            provider_name,
            messages,
            model=model_id,
            temperature=body.get("temperature"),
            max_tokens=int(body.get("max_tokens") or 4096),
            tools=body.get("tools"),
        )
    except PaidProviderError as exc:
        logger.warning("Pi paid cloud call failed (%s): %s", provider_name, exc)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Unexpected Pi paid cloud error (%s): %s", provider_name, exc)
        return None

    reply_text = (((oai_data.get("choices") or [{}])[0].get("message") or {}).get("content", "") or "")
    if not is_streaming and not is_native:
        return JSONResponse(content=oai_data)
    return triage._command_response(reply_text, is_streaming, is_native)


async def _evaluate_wake_desktop_policy(requested_model: str) -> tuple[bool, bool, str, str]:
    """Check `hu.ma.n` ActionPolicyGate for `edge.wake_desktop` before sending WoL."""
    if edge_state.http_client is None:
        return True, False, "", ""
    hub_url = (os.getenv("HUMAN_BODY_URL", "").strip() or edge_state.HUMAN_BODY_URL).rstrip("/")
    headers = edge_state._human_headers()
    try:
        ev = await edge_state.http_client.post(
            f"{hub_url}/v1/policy/evaluate",
            json={"capability": "edge.wake_desktop", "risk": "privileged"},
            headers=headers,
            timeout=3.0,
        )
        if ev.status_code != 200:
            return True, False, "", ""
        data = ev.json()
        if data.get("allowed", True):
            return True, False, "", str(data.get("reason", ""))

        requires_confirm = bool(data.get("requires_owner_confirm", False))
        reason = str(data.get("reason", "Desktop wake requires owner approval."))
        approval_id = ""
        if requires_confirm:
            apr_resp = await edge_state.http_client.post(
                f"{hub_url}/v1/approvals/request",
                json={
                    "capability": "edge.wake_desktop",
                    "organ_id": "pi-edge",
                    "reason": f"Wake Desktop PC to serve model '{requested_model}'",
                    "payload_preview": {"model": requested_model, "trigger": "chat_request"},
                },
                headers=headers,
                timeout=3.0,
            )
            if apr_resp.status_code == 200:
                approval_id = str(apr_resp.json().get("approval_id", ""))
                try:
                    from cortex.nerves.telegram_bot import send_telegram_notification

                    await send_telegram_notification(
                        text=(
                            f"🔐 Approval needed (`{approval_id}`): Wake Desktop PC for `{requested_model}`.\n"
                            f"Reply `/approve_action {approval_id}` or `/deny_action {approval_id}` "
                            "(or decide in the Dashboard Permissions tab)."
                        ),
                        http_client=edge_state.http_client,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Optional Telegram approval push skipped: %s", exc)
        return False, requires_confirm, approval_id, reason
    except (httpx.HTTPError, OSError, ValueError):
        return True, False, "", ""


async def _forward_to_desktop(body: dict, path: str, is_native: bool, is_streaming: bool):
    """Forward a request to the desktop orchestrator, honoring paid-on-Pi & wake permissions."""
    requested_model = (body.get("model") or "Bob").strip()

    paid_prov, paid_mod = triage._parse_explicit_paid_model(requested_model)
    if paid_prov:
        paid_resp = await _try_paid_model_on_pi(
            body,
            requested_model,
            is_streaming,
            is_native,
            force_provider=paid_prov,
            force_model=paid_mod,
        )
        if paid_resp is not None:
            logger.info("Handled explicit paid model '%s' directly on Pi Hub (zero GPU).", requested_model)
            return paid_resp

    if not await wol.is_desktop_online():
        allowed, req_confirm, approval_id, reason = await _evaluate_wake_desktop_policy(requested_model)
        if not allowed:
            if triage._is_bob_auto(requested_model) and edge_state.PI_PAID_OFFLINE_FALLBACK:
                paid_resp = await _try_paid_model_on_pi(body, requested_model, is_streaming, is_native)
                if paid_resp is not None:
                    logger.info("Desktop asleep & wake gated; answered via Pi paid cloud fallback.")
                    return paid_resp
            if req_confirm:
                msg = (
                    "🔐 **Desktop PC is offline** and `edge.wake_desktop` requires your approval.\n\n"
                    f"- Reason: {reason}\n"
                    + (f"- Approval ID: `{approval_id}`\n" if approval_id else "")
                    + "- Approve in Telegram with `/approve_action "
                    + (approval_id or "<id>")
                    + "` or in the **Dashboard -> Permissions** tab.\n"
                    "- Tip: Drag `edge.wake_desktop` to **Auto-Allow** in the Dashboard if you want automatic Wake-on-LAN."
                )
            else:
                msg = (
                    "⛔ **Desktop PC is offline** and `edge.wake_desktop` is currently **blocked**.\n\n"
                    f"Reason: {reason}\n"
                    "Update the policy in the **Dashboard -> Permissions** tab or wake manually with `/wake`."
                )
            return triage._command_response(msg, is_streaming, is_native)

        logger.info("Desktop offline for heavy request. Initiating wake sequence...")
        ready = await wol.ensure_desktop_ready()
        if not ready:
            if edge_state.PI_PAID_OFFLINE_FALLBACK:
                paid_resp = await _try_paid_model_on_pi(body, requested_model, is_streaming, is_native)
                if paid_resp is not None:
                    logger.info("Desktop wake failed; fell back to Pi paid cloud model.")
                    return paid_resp
            msg = (
                "⚠️ **Desktop is offline** and could not be woken up.\n\n"
                "Please check that:\n"
                "- Wake-on-LAN is enabled in BIOS\n"
                "- The desktop is connected via Ethernet\n"
                "- `WAKER_TOKEN` is correct in `.env`\n"
                "- SSH keys are set up (`ssh-copy-id`)"
            )
            return triage._command_response(msg, is_streaming, is_native)

    target_url = f"{edge_state.DESKTOP_ORCHESTRATOR_URL}{path}"
    headers = {"X-Forwarded-By-Router": "true", "Content-Type": "application/json"}
    logger.info("Forwarding to desktop: %s", target_url)

    if not is_streaming:
        try:
            resp = await edge_state.http_client.post(target_url, json=body, headers=headers, timeout=600.0)
            return JSONResponse(content=resp.json(), status_code=resp.status_code)
        except httpx.ConnectError:
            return JSONResponse(status_code=502, content={"error": "Desktop orchestrator is not responding."})
        except Exception as e:  # noqa: BLE001
            safe_err = redact_secrets_in_text(str(e))
            logger.error("Desktop forward failed: %s", safe_err)
            return JSONResponse(status_code=502, content={"error": f"Desktop unreachable: {safe_err}"})

    return StreamingResponse(
        _proxy_stream_desktop(target_url, body, is_native, headers),
        media_type="application/x-ndjson" if is_native else "text/event-stream",
    )
