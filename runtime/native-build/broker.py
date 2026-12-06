"""Approved build inputs and optional paid patch broker. Runs only on the supervisor."""
import base64
import json
from pathlib import Path
import re
import socket

from jsonschema import ValidationError, validators

from isolation import LIMIT, canonical, digest, require

DEFS = json.loads((Path(__file__).resolve().parents[2] / "contracts/build-v1/messages.schema.json").read_text())["$defs"]


def decode(data):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "Duplicate JSON fields")
        return result
    return json.loads(data, object_pairs_hook=unique)


def _is_integer(checker, instance):
    # Match the closed contract: JSON integers only. Booleans and floats such as 1.0 are rejected.
    return type(instance) is int


def _pattern(validator, pattern, instance, schema):
    # The contract anchors identifiers with fullmatch. The stock keyword uses search, which
    # lets "$" accept a trailing newline.
    if validator.is_type(instance, "string") and not re.fullmatch(pattern, instance):
        yield ValidationError(f"{instance!r} does not fully match {pattern!r}")


_Validator = validators.extend(
    validators.Draft202012Validator,
    validators={"pattern": _pattern},
    type_checker=validators.Draft202012Validator.TYPE_CHECKER.redefine("integer", _is_integer),
)


def validate(value, schema):
    """Validate against FW01's closed submit, identity, lookup and cancel schemas with jsonschema."""
    root = {**schema, "$defs": DEFS}
    try:
        _Validator(root).validate(value)
    except ValidationError as error:
        raise ValueError(f"Invalid message: {error.message}") from None


def broker_timeout(profile):
    seconds = profile.get("timeout_seconds", 15)
    require(type(seconds) is int and 1 <= seconds <= 600, "Invalid broker timeout")
    return seconds


def provider_patch(profile, identity, inputs, pack):
    request = dict(identity=identity, max_cents=profile["max_cents"], inputs=inputs,
                   checkout_pack=base64.b64encode(pack).decode())
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(broker_timeout(profile))
        sock.connect(profile["socket"])
        sock.sendall(canonical(request).encode() + b"\n")
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as stream:
            data = stream.readline(LIMIT + 1)
    require(len(data) <= LIMIT and data.endswith(b"\n"), "Incomplete broker response")
    result = decode(data)
    require(result["identity"] == identity and type(result["total_cents"]) is int
            and 0 <= result["total_cents"] <= profile["max_cents"], "Invalid broker receipt")
    patch = base64.b64decode(result["patch"], validate=True)
    require(len(patch) <= LIMIT // 2, "Provider patch too large")
    return patch, result["total_cents"]


def dependency(config):
    spec = config.get("dependency")
    if not spec:
        return b""
    with open(spec["path"], "rb") as src:
        data = src.read(LIMIT + 1)
    require(len(data) <= LIMIT and digest(data) == spec["digest"], "Dependency digest mismatch")
    return data
