"""Meter one physical, non-retrying Chat Completions transport call at a time."""

import hashlib
import json
import os
import uuid


def append_event(path, event):
    # Each benchmark invocation owns a fresh output directory and a single writer.
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(event, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def read_events(path):
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative integer token count")
    return value


def chat_usage(response):
    """Chat Completions includes cached tokens in prompt_tokens."""
    raw = response.get("usage")
    if not isinstance(raw, dict):
        return None
    if raw.get("prompt_tokens") is None or raw.get("completion_tokens") is None:
        return None
    input_tokens = count(raw["prompt_tokens"])
    output_tokens = count(raw["completion_tokens"])
    details = raw.get("prompt_tokens_details")
    if details is not None and not isinstance(details, dict):
        raise ValueError("Expected prompt token details to be an object")
    cached = (details or {}).get("cached_tokens")
    if cached is not None and count(cached) > input_tokens:
        raise ValueError("Cached tokens exceed input tokens")
    return {"input": input_tokens, "cached_input": cached, "output": output_tokens}


def metered_send(body, send_once, emit, *, trial_id, attempt, request_id=None):
    """Forward the exact bytes. An interrupted send leaves a request with unknown usage."""
    if request_id is None:
        request_id = uuid.uuid4().hex
    emit({"kind": "request", "request_id": request_id, "trial_id": trial_id,
          "attempt": attempt, "payload_sha256": hashlib.sha256(body).hexdigest()})
    response = send_once(body)
    try:
        usage = chat_usage(response)
        status = "reported" if usage is not None else "missing"
    except ValueError:
        # An unusable billing field must not change the model's answer.
        usage, status = None, "invalid"
    emit({"kind": "receipt", "request_id": request_id, "response_id": response.get("id"),
          "usage": usage, "usage_status": status})
    return response


def score(manifest, events, outcomes):
    """Reconcile one campaign arm. Never infer zero usage from a missing receipt."""
    assigned = set(manifest["trial_ids"])
    if not assigned or len(assigned) != len(manifest["trial_ids"]):
        raise ValueError("Expected distinct assigned trial IDs")
    requests, receipts, provider_ids, ids_by_request = {}, {}, {}, {}
    for event in events:
        key = event["request_id"]
        if event["kind"] == "request":
            if event["trial_id"] not in assigned or requests.setdefault(key, event) != event:
                raise ValueError("Unknown trial or conflicting request identity")
        elif event["kind"] == "receipt":
            if key not in requests:
                raise ValueError("Receipt has no recorded request")
            provider_id = event["response_id"]
            if provider_id is not None:
                if (provider_ids.setdefault(provider_id, key) != key
                        or ids_by_request.setdefault(key, provider_id) != provider_id):
                    raise ValueError("Ambiguous provider response identity")
            usage = event["usage"]
            if usage is not None:
                if receipts.setdefault(key, usage) != usage:
                    raise ValueError("Conflicting usage for the same request")
                input_tokens = count(usage["input"])
                count(usage["output"])
                if usage["cached_input"] is not None and count(usage["cached_input"]) > input_tokens:
                    raise ValueError("Cached tokens exceed input tokens")
        else:
            raise ValueError("Unknown usage event")

    finished = {}
    for row in outcomes:
        key = row["trial_id"]
        if key not in assigned or finished.setdefault(key, row) != row:
            raise ValueError("Unknown trial or conflicting outcome")
        if type(row["verified"]) is not bool or type(row["first_attempt_verified"]) is not bool:
            raise ValueError("Expected boolean verification results")
        if row["first_attempt_verified"] and not row["verified"]:
            raise ValueError("First-attempt success requires a verified outcome")
    attempted = {r["trial_id"] for r in requests.values()}
    if any(r["verified"] and r["trial_id"] not in attempted for r in finished.values()):
        raise ValueError("Verified trial has no recorded model request")
    verified = sum(row["verified"] for row in finished.values())
    known_input = sum(u["input"] for u in receipts.values())
    known_output = sum(u["output"] for u in receipts.values())
    complete = len(requests) == len(receipts) and set(finished) == assigned
    cached_complete = complete and all(u["cached_input"] is not None for u in receipts.values())
    return {
        "mode": manifest["mode"], "usage_source": manifest["usage_source"],
        "assigned_trials": len(assigned), "finished_trials": len(finished),
        "first_attempt_verified": sum(row["first_attempt_verified"] for row in finished.values()),
        "verified_trials": verified, "requests": len(requests),
        "requests_with_usage": len(receipts), "complete": complete,
        "known_input_tokens": known_input, "known_output_tokens": known_output,
        "cached_input_tokens": sum(u["cached_input"] for u in receipts.values()) if cached_complete else None,
        "input_per_verified": known_input / verified if complete and verified else None,
        "total_tokens_per_verified": (known_input + known_output) / verified if complete and verified else None,
    }
