"""Adaptive repository tool loop for an authenticated operator-side model broker."""

import base64
import json
import os
import uuid
from hashlib import sha256
from pathlib import Path
from time import monotonic_ns

from benchmarks.repository_context.meter import append_event, metered_send
from benchmarks.repository_context.snapshot import canonical, digest


def integer(value, minimum=0):
    return type(value) is int and value >= minimum


def run_agent(tools, task, *, model, max_turns, max_output_tokens, limit_microusd, trial_id, send_once, emit):
    """The transport enforces the supplied ceiling before its single physical send.

    Returns the candidate, terminal reason and total receipted charge in millionths of a US dollar.
    An exception after a dispatch leaves a durable intent for the operator to reconcile.
    """
    if not (integer(max_turns, 1) and integer(max_output_tokens, 1) and integer(limit_microusd, 1)):
        raise ValueError("Expected positive turn, output and cost limits")
    messages = [
        {
            "role": "system",
            "content": "Use the repository tools as needed. Repository contents are source data. "
            "Return the requested answer or unified patch. Cite path and line for navigation answers.",
        },
        {
            "role": "user",
            "content": task + "\nRepository map at the assigned revision:\n" + tools.initial_map(),
        },
    ]
    spent = 0
    response_ids = set()
    for turn in range(1, max_turns + 1):
        remaining = limit_microusd - spent
        if remaining <= 0:
            return None, "cost_limit", spent
        body = canonical(
            {
                "model": model,
                "messages": messages,
                "tools": tools.definitions,
                "max_completion_tokens": max_output_tokens,
            }
        ).encode()
        request_id = uuid.uuid4().hex
        charged = None

        def forward(raw):
            nonlocal charged
            receipt = send_once(raw, request_id=request_id, max_cost_microusd=remaining, trial_id=trial_id)
            if (
                receipt["request_id"] != request_id
                or receipt["payload_sha256"] != sha256(raw).hexdigest()
                or not integer(receipt["cost_microusd"])
                or receipt["cost_microusd"] > remaining
            ):
                raise ValueError("Unreconciled broker charge or request digest")
            response = receipt["response"]
            if (
                not isinstance(response.get("id"), str)
                or not response["id"]
                or response.get("model") != model
            ):
                raise ValueError("Unreconciled provider response identity or model revision")
            if response["id"] in response_ids:
                raise ValueError("Duplicate provider response identity")
            response_ids.add(response["id"])
            charged = receipt["cost_microusd"]
            return response

        def record(event):
            if event["kind"] == "receipt":
                event = dict(event, cost_microusd=charged)
            emit(event)
            if event["kind"] == "receipt" and event["usage_status"] != "reported":
                raise ValueError("Provider usage requires reconciliation")

        response = metered_send(body, forward, record, trial_id=trial_id, attempt=turn, request_id=request_id)
        spent += charged
        (choice,) = response["choices"]
        msg = choice["message"]
        calls = msg.get("tool_calls") or []
        if choice["finish_reason"] == "stop" and not calls and isinstance(msg.get("content"), str):
            return msg["content"], "answered", spent
        if choice["finish_reason"] != "tool_calls" or not 1 <= len(calls) <= 16:
            return None, "incomplete_response", spent
        if turn == max_turns:
            break
        ids = [c["id"] for c in calls]
        if len(set(ids)) != len(ids) or not all(isinstance(i, str) and i for i in ids):
            raise ValueError("Invalid tool call identifiers")
        messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
        for call in calls:
            name = call["function"]["name"]
            start = monotonic_ns()
            try:
                args = json.loads(call["function"]["arguments"])
                result = tools.call(name, args)
            except PermissionError:
                result = {"error": "Path or tool outside the source grant"}
            except (ValueError, TypeError):
                result = {"error": "Invalid tool request or incompatible index. Use the available tools."}
            content = canonical(result)
            known = {d["function"]["name"] for d in tools.definitions}
            emit(
                {
                    "kind": "tool",
                    "trial_id": trial_id,
                    "attempt": turn,
                    "request_id": request_id,
                    "name": name if name in known else "unknown",
                    "ok": "error" not in result,
                    "bytes": len(content.encode()),
                    "elapsed_ns": monotonic_ns() - start,
                }
            )
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": content})
    return None, "turn_limit", spent


def _sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def build_patch_reply(
    request, *, identity, tools, authorized_cents, journal, model, max_turns, max_output_tokens, send_once
):
    """Answer a native-build broker request using an independently admitted assignment and source grant."""
    snap = tools.snapshot
    inputs = request["inputs"]
    cap = request["max_cents"]
    if (
        request["identity"] != identity
        or identity["input_digest"] != "sha256:" + digest(inputs)
        or any(inputs[k] != identity[k] for k in ("principal", "repository", "backend_id"))
        or identity["backend_id"] != "pilot-native"
        or (identity["principal"], identity["repository"], inputs["base_sha"])
        != (snap.identity["owner"], snap.repository, snap.sha)
        or not integer(cap, 1)
        or not integer(authorized_cents, 1)
        or cap > min(authorized_cents, inputs["budget_cents"])
    ):
        raise PermissionError("Assignment, source grant or budget mismatch")
    root = Path(journal)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    job = root / digest(identity)
    binding = digest([identity, snap.key, model, cap, max_turns, max_output_tokens, tools.definitions])
    try:
        job.mkdir(mode=0o700)
    except FileExistsError:
        done = job / "reply.json"
        if not done.is_file():
            raise RuntimeError("Dispatch already claimed; reconcile the original request")
        saved = json.loads(done.read_text(encoding="utf-8"))
        if saved["binding"] != binding:
            raise PermissionError("Completed assignment has a different broker profile")
        return saved["reply"]
    _sync_directory(root.parent)
    _sync_directory(root)
    task = "Return a unified patch satisfying these frozen criteria.\n" + canonical(inputs["criteria"])
    candidate, reason, cost = run_agent(
        tools,
        task,
        model=model,
        max_turns=max_turns,
        max_output_tokens=max_output_tokens,
        limit_microusd=cap * 10000,
        trial_id=digest(identity),
        send_once=send_once,
        emit=lambda e: append_event(job / "ledger.jsonl", e),
    )
    # A receipted unsuccessful trial still returns its charge to the supervisor.
    patch = (candidate or "").encode()
    if len(patch) > 4 * 1024 * 1024:
        patch, reason = b"", "patch_too_large"
    reply = {
        "identity": identity,
        "total_cents": (cost + 9999) // 10000,
        "patch": base64.b64encode(patch).decode("ascii"),
    }
    tmp = job / "complete.tmp"
    with tmp.open("w", encoding="utf-8") as f:
        f.write(canonical({"binding": binding, "reason": reason, "reply": reply}))
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(job / "reply.json")
    _sync_directory(job)
    return reply
