"""Supervisor-side source broker and Docker launcher. No host mounts or guest credentials."""
import asyncio
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

LIMIT = 8 * 1024 * 1024
GUEST = Path(__file__).with_name("guest.py")
DOCKER = ["docker", "--host=unix:///var/run/docker.sock"]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


async def _run(argv, data, limit, timeout, env, check):
    """Bound stdout while the child is running. Never echo tool output into receipts."""
    proc = await asyncio.create_subprocess_exec(*argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                stderr=subprocess.DEVNULL, env=env)

    async def receive():
        buf = bytearray()
        while True:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                return bytes(buf)
            buf.extend(chunk)
            require(len(buf) <= limit, "Tool output exceeds pilot limit")

    async def send():
        try:
            proc.stdin.write(data)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    try:
        _, output = await asyncio.wait_for(asyncio.gather(send(), receive()), timeout)
        code = await asyncio.wait_for(proc.wait(), timeout)
        if check:
            require(code == 0, "Tool failed: " + Path(argv[0]).name)
            return output
        return code, output
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            # Drain the pipe so a child stopped at the output limit can be reaped.
            await proc.stdout.read()
            await proc.wait()


def run(argv, data=b"", limit=LIMIT, timeout=30, env=None, check=True):
    return asyncio.run(_run(argv, data, limit, timeout, env, check))


def checkout_pack(config, inputs):
    base = inputs["base_sha"]
    require(re.fullmatch("[0-9a-f]{40}", base), "Invalid base SHA")
    argv = ["git", "--no-replace-objects", "-C", config["mirror"]]
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"}
    run(argv + ["merge-base", "--is-ancestor", base, config["base_ref"]], env=env)
    tree = run(argv + ["rev-parse", base + "^{tree}"], env=env).strip()
    entries = run(argv + ["ls-tree", "-r", "-t", "--format=%(objecttype) %(objectname)", base],
                  limit=1024 * 1024, env=env).splitlines()
    objects = {base.encode(), tree}
    for entry in entries:
        kind, oid = entry.split()
        require(kind in (b"tree", b"blob"), "Submodules require a separate approved input")
        objects.add(oid)
    sizes = run(argv + ["cat-file", "--batch-check=%(objectsize)"],
                b"\n".join(sorted(objects)) + b"\n", env=env)
    require(sum(map(int, sizes.splitlines())) <= LIMIT, "Checkout exceeds pilot limit")
    return run(argv + ["pack-objects", "--stdout"], b"\n".join(sorted(objects)) + b"\n", env=env)


class Docker:
    def check(self, config):
        info = json.loads(run(DOCKER + ["info", "--format", "{{json .}}"]))
        require(info.get("CgroupVersion") == "2" and all(info.get(key) for key in
                ("MemoryLimit", "PidsLimit", "CpuCfsQuota"))
                and any("seccomp" in s for s in (info.get("SecurityOptions") or [])),
                "Docker requires cgroup v2 memory, CPU, PID and seccomp enforcement")
        inspect = json.loads(run(DOCKER + ["image", "inspect", config["image"]]))[0]
        require(inspect["Id"] == config["image"] and not inspect["Config"].get("Volumes"),
                "Expected an installed immutable image without declared volumes")

    def create(self, name, config, *, bootstrap=None):
        # Docker clients can inject configured proxy variables even for network=none.
        args = ["--name", name, "--pull=never", "-i", "--network=none", "--read-only",
                "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--cgroupns=private", "--memory=512m", "--memory-swap=512m", "--cpus=1",
                "--pids-limit=64", "--log-driver=none", "--ulimit", "nofile=256:256",
                "--tmpfs", "/work:rw,nosuid,nodev,size=128m,mode=0700,uid=65534,gid=65534",
                "--workdir=/work", "--entrypoint=/usr/bin/timeout"]
        for key in ("HTTP_PROXY","HTTPS_PROXY","FTP_PROXY","NO_PROXY","ALL_PROXY"):
            args.extend(["-e", key + "=", "-e", key.lower() + "="])
        run(DOCKER + ["create"] + args + [config["image"], "--signal=KILL", str(config["timeout_seconds"]),
              "/usr/local/bin/python3", "-I", "-B", "-c", GUEST.read_text() if bootstrap is None else bootstrap])

    def execute(self, name, config, payload):
        data = run(DOCKER + ["start", "-ai", name], canonical(payload).encode(),
                   timeout=config["timeout_seconds"])
        result = json.loads(data)
        require(isinstance(result, dict) and re.fullmatch("[a-f0-9]{40}", result["head_sha"]),
                "Invalid candidate identity")
        pack = base64.b64decode(result["pack"], validate=True)
        require(len(pack) <= LIMIT // 2 and (not pack or pack.startswith(b"PACK")),
                "Invalid candidate pack")
        require(bool(pack) == (result["head_sha"] != payload["base"]), "Candidate base mismatch")
        return {"head_sha": result["head_sha"], "pack": result["pack"]}

    def remove(self, name):
        # A daemon outage must never be mistaken for an absent/stopped container.
        found = run(DOCKER + ["ps", "-aq", "--filter", "name=^/" + name + "$"]).strip()
        if found:
            run(DOCKER + ["rm", "-f", name])
