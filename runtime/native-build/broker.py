"""Approved build inputs and optional paid patch broker. Runs only on the supervisor."""
import base64
import json
from pathlib import Path
import re
import socket

from isolation import LIMIT, canonical, digest, require

DEFS = json.loads((Path(__file__).resolve().parents[2] / "contracts/build-v1/messages.schema.json").read_text())["$defs"]


def decode(data):
    def unique(pairs):
        result = dict(pairs)
        require(len(result) == len(pairs), "Duplicate JSON fields")
        return result
    return json.loads(data, object_pairs_hook=unique)


def validate(value, schema):
    """Evaluate the keywords in FW01's closed submit, identity, lookup and cancel schemas."""
    if "$ref" in schema:
        return validate(value, DEFS[schema["$ref"].split("/")[-1]])
    if "const" in schema:
        require(value == schema["const"], "Invalid constant")
    if "enum" in schema:
        require(value in schema["enum"], "Invalid enumeration")
    kind = schema.get("type")
    if kind == "object":
        require(isinstance(value, dict) and set(value) == set(schema["required"]), "Invalid fields")
        for key, prop in schema["properties"].items():
            validate(value[key], prop)
    elif kind == "string":
        require(isinstance(value, str) and schema.get("minLength", 0) <= len(value)
                <= schema.get("maxLength", len(value)), "Invalid string")
        if "pattern" in schema:
            require(re.fullmatch(schema["pattern"], value), "Invalid identifier")
    elif kind == "integer":
        require(type(value) is int and schema["minimum"] <= value <= schema["maximum"], "Invalid integer")
    elif kind == "array":
        require(isinstance(value, list) and len(value) >= schema["minItems"], "Invalid array")
        for item in value:
            validate(item, schema["items"])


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
