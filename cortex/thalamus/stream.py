"""Streaming relay and format translation between Ollama NDJSON and OpenAI SSE."""

from __future__ import annotations

import asyncio
import json
import logging
import re

from cortex.brainstem import vram
from cortex.prefrontal.state import state

logger = logging.getLogger("Bob-Orchestrator")


async def stream_proxy(
    url: str,
    body: dict,
    lock: asyncio.Lock,
    is_native: bool = False,
    backend_is_ollama: bool = True,
    request_headers: dict | None = None,
    response_model: str = "Bob",
    enable_scrubber: bool = False,
):
    """Proxy a streaming response while managing VRAM locks and format translation."""
    if request_headers is None:
        request_headers = {}
    lock_released = False
    turn_throughput = 0
    sent_done = False
    has_client_tools = bool(body.get("tools"))

    accumulated_tool_calls: dict[int, dict] = {}
    captured_timings: dict = {}
    captured_usage: dict = {}
    pending_finish_reason: str | None = None
    total_content_chars = 0
    total_reasoning_chars = 0

    def _release():
        nonlocal lock_released
        if not lock_released:
            lock_released = True
            state.active_activity = "idle"
            try:
                lock.release()
            except RuntimeError:
                pass

    def _build_native_done_chunk(content_text: str = "") -> dict:
        chunk: dict = {
            "model": response_model,
            "message": {"role": "assistant", "content": content_text},
            "done": True,
            "done_reason": pending_finish_reason or "stop",
        }
        prompt_n = captured_timings.get("prompt_n")
        if prompt_n is None:
            prompt_n = captured_usage.get("prompt_tokens")
        pred_n = captured_timings.get("predicted_n")
        if pred_n is None:
            pred_n = captured_usage.get("completion_tokens")
        prompt_ms = captured_timings.get("prompt_ms")
        pred_ms = captured_timings.get("predicted_ms")

        if prompt_n is not None:
            chunk["prompt_eval_count"] = int(prompt_n)
        if prompt_ms is not None:
            chunk["prompt_eval_duration"] = max(1, int(float(prompt_ms) * 1_000_000))
        if pred_n is not None:
            chunk["eval_count"] = int(pred_n)
        if pred_ms is not None:
            chunk["eval_duration"] = max(1, int(float(pred_ms) * 1_000_000))
        if prompt_ms is not None or pred_ms is not None:
            total_ms = float(prompt_ms or 0.0) + float(pred_ms or 0.0)
            chunk["total_duration"] = max(1, int(total_ms * 1_000_000))
        return chunk

    def _build_native_tool_call_chunks() -> list[dict]:
        """Translate accumulated OpenAI streamed tool_calls for Ollama native clients."""
        if not accumulated_tool_calls:
            return []
        if has_client_tools:
            ollama_tcs = []
            for idx in sorted(accumulated_tool_calls):
                tc = accumulated_tool_calls[idx]
                raw_args = tc.get("arguments", "")
                try:
                    parsed_args = json.loads(raw_args) if raw_args else {}
                except json.JSONDecodeError:
                    parsed_args = {"raw": raw_args}
                ollama_tcs.append({
                    "id": tc.get("id") or f"call_{idx}",
                    "type": "function",
                    "index": idx,
                    "function": {
                        "name": tc.get("name", ""),
                        "arguments": parsed_args,
                    },
                })
            return [{
                "model": response_model,
                "message": {"role": "assistant", "content": "", "tool_calls": ollama_tcs},
                "done": False,
            }]
        rendered_parts = []
        for idx in sorted(accumulated_tool_calls):
            tc = accumulated_tool_calls[idx]
            name = tc.get("name", "output")
            raw_args = tc.get("arguments", "")
            try:
                parsed = json.loads(raw_args) if raw_args else {}
                if isinstance(parsed, dict):
                    code_val = parsed.get("content") or parsed.get("code") or parsed.get("html") or parsed.get("source")
                    if isinstance(code_val, str) and code_val.strip():
                        lang = parsed.get("language") or ("html" if "<html" in code_val.lower() or "<!doctype" in code_val.lower() else "")
                        rendered_parts.append(f"```{lang}\n{code_val}\n```")
                        continue
            except json.JSONDecodeError:
                pass
            if raw_args:
                rendered_parts.append(f"```json\n// {name}\n{raw_args}\n```")
        if rendered_parts:
            return [{
                "model": response_model,
                "message": {"role": "assistant", "content": "\n\n" + "\n\n".join(rendered_parts)},
                "done": False,
            }]
        return []

    backend_sends_native = backend_is_ollama and is_native

    try:
        state.active_activity = "generating"
        state.active_model = response_model
        async with state.http_client.stream("POST", url, json=body, timeout=600.0) as resp:
            if resp.status_code != 200:
                error_body = ""
                async for chunk in resp.aiter_bytes():
                    error_body += chunk.decode("utf-8", errors="ignore")
                error_msg = error_body[:200].strip() or "Backend unavailable"
                logger.error(f"Backend error ({resp.status_code}): {error_body[:500]}")
                if is_native:
                    yield f'{json.dumps({"model": response_model, "message": {"role": "assistant", "content": f"⚠️ {error_msg}"}, "done": True})}\n'.encode()
                else:
                    err_chunk = {
                        "id": "chatcmpl-Bob",
                        "object": "chat.completion.chunk",
                        "model": response_model,
                        "choices": [{"index": 0, "delta": {"content": f"⚠️ {error_msg}"}, "finish_reason": "stop"}],
                    }
                    yield f"data: {json.dumps(err_chunk)}\n\n".encode()
                    yield b"data: [DONE]\n\n"
                return

            line_iter = resp.aiter_lines().__aiter__()
            scrub_disabled = (not enable_scrubber) or (request_headers.get("X-No-Scrub", "false").lower() == "true")
            next_line_task = asyncio.create_task(line_iter.__anext__())

            content_buffer = ""
            lookahead_buffer = ""
            in_tool_tag = False
            in_progress_block = False
            active_tag_name = ""
            seen_openers: set[str] = set()

            while True:
                try:
                    done, _ = await asyncio.wait(
                        [next_line_task],
                        timeout=60.0,
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if next_line_task not in done:
                        if not is_native:
                            yield b": heartbeat\n\n"
                        continue

                    try:
                        line = next_line_task.result()
                        next_line_task = asyncio.create_task(line_iter.__anext__())
                    except StopAsyncIteration:
                        break

                    if not line:
                        continue
                except Exception as e:  # noqa: BLE001
                    logger.error(f"Iterator error: {e}")
                    break

                if backend_sends_native:
                    try:
                        data = json.loads(line)
                        data["model"] = response_model
                        msg_tcs = (data.get("message") or {}).get("tool_calls") or []
                        if any(
                            vram.is_image_tool_call_name((tc.get("function") or {}).get("name", ""))
                            for tc in msg_tcs
                            if isinstance(tc, dict)
                        ):
                            await vram.unload_all_llms_for_comfyui()
                        if data.get("done"):
                            sent_done = True
                        yield f"{json.dumps(data)}\n".encode()
                    except (json.JSONDecodeError, TypeError, KeyError):
                        yield f"{line}\n".encode()
                else:
                    if not line.startswith("data: "):
                        continue
                    if line == "data: [DONE]":
                        final_fix = lookahead_buffer
                        lookahead_buffer = ""
                        if in_tool_tag and active_tag_name:
                            if content_buffer:
                                final_fix += "\n\n" + content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                                content_buffer = ""
                            final_fix += f"</{active_tag_name}>"
                            in_tool_tag = False
                            active_tag_name = ""

                        if any(vram.is_image_tool_call_name(tc.get("name", "")) for tc in accumulated_tool_calls.values()):
                            await vram.unload_all_llms_for_comfyui()

                        if is_native:
                            if not sent_done:
                                tc_count = len(accumulated_tool_calls)
                                for tc_chunk in _build_native_tool_call_chunks():
                                    yield f"{json.dumps(tc_chunk)}\n".encode()
                                accumulated_tool_calls.clear()
                                sent_done = True
                                logger.info(
                                    f"[Stream] done: model={response_model} finish={pending_finish_reason} "
                                    f"content={total_content_chars}c reasoning={total_reasoning_chars}c tool_calls={tc_count}"
                                )
                                yield f"{json.dumps(_build_native_done_chunk(final_fix))}\n".encode()
                        else:
                            if final_fix:
                                flush_chunk = {
                                    "id": "chatcmpl-Bob",
                                    "object": "chat.completion.chunk",
                                    "model": response_model,
                                    "choices": [{"index": 0, "delta": {"content": final_fix}, "finish_reason": None}],
                                }
                                yield f"data: {json.dumps(flush_chunk)}\n\n".encode()
                            yield b"data: [DONE]\n\n"
                            sent_done = True
                        continue

                    try:
                        data = json.loads(line[6:])
                    except (json.JSONDecodeError, TypeError):
                        continue

                    if isinstance(data.get("timings"), dict):
                        captured_timings.update(data["timings"])
                    if isinstance(data.get("usage"), dict):
                        captured_usage.update(data["usage"])

                    choices = data.get("choices") or []
                    if not choices:
                        if not is_native and (data.get("usage") or data.get("timings")):
                            data["model"] = response_model
                            yield f"data: {json.dumps(data)}\n\n".encode()
                        continue

                    data["model"] = response_model
                    if "id" in data:
                        data["id"] = "chatcmpl-Bob"

                    choice0 = choices[0]
                    delta = choice0.get("delta") or {}
                    finish_reason = choice0.get("finish_reason")
                    content = delta.get("content") or ""
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    delta_tool_calls = delta.get("tool_calls") or []
                    total_content_chars += len(content)
                    total_reasoning_chars += len(reasoning)

                    if delta_tool_calls:
                        for tc in delta_tool_calls:
                            idx = tc.get("index", 0)
                            entry = accumulated_tool_calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                entry["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["name"] += fn["name"]
                            if fn.get("arguments"):
                                entry["arguments"] += fn["arguments"]

                    if content and not in_tool_tag:
                        turn_throughput += len(content)
                        if turn_throughput > 100000:
                            logger.error(f"[Safety Monitor] Analytical capacity exceeded ({turn_throughput} chars). Triggering stability protocol.")
                            closure = ""
                            if in_tool_tag and active_tag_name:
                                closure = f"</{active_tag_name}>\n\n[STABILITY MONITOR: Analytical capacity reached.]\n\n"
                            capped = content + closure + "\n\n[STABILITY PROTOCOL: Analytical reasoning capacity exceeded (100k).]"
                            if is_native:
                                sent_done = True
                                yield f"{json.dumps(_build_native_done_chunk(capped))}\n".encode()
                            else:
                                delta["content"] = capped
                                choice0["finish_reason"] = "length"
                                yield f"data: {json.dumps(data)}\n\n".encode()
                                yield b"data: [DONE]\n\n"
                                sent_done = True
                            return

                    if content and not scrub_disabled:
                        raw_content = lookahead_buffer + content
                        lookahead_buffer = ""

                        if "<" in raw_content and ">" not in raw_content[raw_content.rfind("<"):]:
                            split_idx = raw_content.rfind("<")
                            if len(raw_content) - split_idx < 100:
                                lookahead_buffer = raw_content[split_idx:]
                                content = raw_content[:split_idx]
                                delta["content"] = content
                            else:
                                content = raw_content
                        else:
                            content = raw_content

                        scrub_targets = ["thinking", "thought", "thought_process", "read_file", "write_to_file", "execute_command"]
                        for key, value in list(delta.items()):
                            if isinstance(value, str) and value:
                                for opener in re.findall(r'<\s*([a-zA-Z0-9_]+)\s*>', value):
                                    seen_openers.add(opener.lower())
                                closures = re.findall(r'</\s*([a-zA-Z0-9_]+)\s*>', value, re.IGNORECASE)
                                for closure in closures:
                                    if closure.lower() not in seen_openers and closure.lower() in scrub_targets:
                                        logger.warning(f"[Scrubber] Stripped dangling tag from delta['{key}']: </{closure}>")
                                        value = re.sub(f'</\\s*{re.escape(closure)}\\s*>', "", value, flags=re.IGNORECASE)
                                delta[key] = value

                        content = delta.get("content") or ""

                        if in_tool_tag:
                            if "<task_progress>" in content:
                                in_progress_block = True
                                content_buffer += content
                                content = " "
                            elif "</task_progress>" in content:
                                in_progress_block = False
                                content_buffer += content
                                content = " "
                            elif active_tag_name and f"</{active_tag_name}>" in content:
                                if content_buffer:
                                    clean_progress = content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                                    content = content + "\n\n" + clean_progress
                                    content_buffer = ""
                                in_tool_tag = False
                                active_tag_name = ""
                            elif in_progress_block:
                                content_buffer += content
                                content = " "
                        else:
                            tag_match = re.search(r'<([a-z0-9_]+)>', content)
                            if tag_match:
                                tag_name = tag_match.group(1)
                                if tag_name in [
                                    "read_file", "write_to_file", "search_files", "execute_command",
                                    "list_files", "list_dir", "grep_search", "read_browser_page",
                                    "replace_in_file", "insert_content", "ask_followup_question", "attempt_completion",
                                ]:
                                    in_tool_tag = True
                                    active_tag_name = tag_name
                                    logger.info(f"[Scrubber] Detected tool call across window: <{tag_name}>.")
                        delta["content"] = content

                    if finish_reason is not None and (lookahead_buffer or (in_tool_tag and active_tag_name)):
                        tail_flush = lookahead_buffer
                        lookahead_buffer = ""
                        if in_tool_tag and active_tag_name:
                            if content_buffer:
                                tail_flush += "\n\n" + content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                                content_buffer = ""
                            tail_flush += f"</{active_tag_name}>"
                            in_tool_tag = False
                            active_tag_name = ""
                        content = content + tail_flush
                        delta["content"] = content

                    if is_native:
                        if finish_reason is not None:
                            pending_finish_reason = finish_reason
                        if not content and not reasoning:
                            continue
                        msg_obj: dict = {"role": "assistant", "content": content}
                        if reasoning:
                            msg_obj["thinking"] = reasoning
                        ollama_chunk: dict = {
                            "model": response_model,
                            "message": msg_obj,
                            "done": False,
                        }
                        yield f"{json.dumps(ollama_chunk)}\n".encode()
                    else:
                        yield f"data: {json.dumps(data)}\n\n".encode()

            if not sent_done:
                final_fix = lookahead_buffer
                if in_tool_tag and active_tag_name:
                    if content_buffer:
                        final_fix += "\n\n" + content_buffer.replace("<task_progress>", "### Progress:\n").replace("</task_progress>", "")
                    final_fix += f"</{active_tag_name}>"
                if is_native:
                    for tc_chunk in _build_native_tool_call_chunks():
                        yield f"{json.dumps(tc_chunk)}\n".encode()
                    yield f"{json.dumps(_build_native_done_chunk(final_fix))}\n".encode()
                else:
                    if final_fix:
                        final_chunk = {
                            "id": "chatcmpl-Bob",
                            "object": "chat.completion.chunk",
                            "model": response_model,
                            "choices": [{"index": 0, "delta": {"content": final_fix}, "finish_reason": "stop"}],
                        }
                        yield f"data: {json.dumps(final_chunk)}\n\n".encode()
                    yield b"data: [DONE]\n\n"

    except (GeneratorExit, asyncio.CancelledError):
        pass
    except Exception as e:  # noqa: BLE001
        logger.error(f"Stream proxy error: {e}")
        if is_native:
            yield f'{json.dumps({"model": response_model, "message": {"role": "assistant", "content": f"⚠️ Error: {e!s}"}, "done": True})}\n'.encode()
        else:
            err_chunk = {
                "id": "chatcmpl-Bob",
                "object": "chat.completion.chunk",
                "model": response_model,
                "choices": [{"index": 0, "delta": {"content": f"\n\n⚠️ **Error:** {e!s}"}, "finish_reason": "error"}],
            }
            yield f"data: {json.dumps(err_chunk)}\n\n".encode()
            yield b"data: [DONE]\n\n"
    finally:
        _release()
