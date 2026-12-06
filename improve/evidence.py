"""Turn verifier output from a failed attempt into bounded, redacted lesson evidence."""
import hashlib
import re

MAX_EXCERPT = 2048
SECRET = re.compile(r"(?i)(gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{16,}|bearer\s+[A-Za-z0-9._-]{16,}|"
                    r"(?:token|password|secret|api[_-]?key)\s*[=:]\s*\S+)")


def redact(text):
    return SECRET.sub("[redacted]", text)


def bounded(text, size):
    return text.encode()[:size].decode("utf-8", "ignore")


def from_artifact(artifact, run_id, attempt, step, template_id):
    """Return evidence for a verifier-failed artifact, or None.

    Only an artifact the independent verifier judged (tests_passed is explicitly False) counts.
    Self-reported success, missing verifier results and passing runs never become evidence.
    """
    if artifact.get("tests_passed") is not False:
        return None
    excerpt = bounded(redact(" ".join(str(artifact.get("body", "")).split())), MAX_EXCERPT)
    if not excerpt:
        return None
    key = f"{run_id}:{attempt}:{step}:{artifact.get('verification_id') or ''}"
    return {"id": hashlib.sha256(key.encode()).hexdigest()[:20], "run_id": run_id, "attempt": attempt,
            "step": step, "template_id": template_id, "verification_id": artifact.get("verification_id"),
            "label": bounded(str(artifact.get("label", "")), 200), "excerpt": excerpt}


METRICS = ("cost_cents", "steps", "duration_s")


def from_pass_artifact(artifact, run_id, attempt, step, template_id):
    """Return efficiency evidence for a verifier-PASSED artifact, or None.

    The verifier must have set tests_passed to exactly True, and the receipt or trajectory metadata
    must carry at least one numeric, non-negative metric (cost_cents, steps, duration_s). Self-reported
    success and artifacts without measurements never count. The excerpt is the approach summary, redacted and capped.
    """
    if artifact.get("tests_passed") is not True:
        return None
    raw = artifact.get("metrics") or {}
    metrics = {k: raw[k] for k in METRICS
               if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool) and raw[k] >= 0}
    if not metrics:
        return None
    excerpt = bounded(redact(" ".join(str(artifact.get("body", "")).split())), MAX_EXCERPT)
    key = f"pass:{run_id}:{attempt}:{step}:{artifact.get('verification_id') or ''}"
    return {"id": hashlib.sha256(key.encode()).hexdigest()[:20], "kind": "efficiency", "run_id": run_id,
            "attempt": attempt, "step": step, "template_id": template_id,
            "verification_id": artifact.get("verification_id"), "label": bounded(str(artifact.get("label", "")), 200),
            "metrics": metrics, "excerpt": excerpt}
