"""Trusted image entry point. All checkout and build commands execute inside this container."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys


def check_isolation():
    root = Path("/sys/fs/cgroup")
    cpu, period = (root / "cpu.max").read_text().split()
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    if not (0 < int(cpu) <= int(period) and 0 < int((root / "memory.max").read_text()) <= 536870912
            and 0 < int((root / "pids.max").read_text()) <= 64 and os.geteuid() == 65534
            and int(status["Seccomp"]) == 2 and int(status["NoNewPrivs"]) == 1
            and int(status["CapEff"], 16) == 0 and os.statvfs("/").f_flag & os.ST_RDONLY
            and set(os.listdir("/sys/class/net")) <= {"lo"}):
        raise RuntimeError("Incomplete job isolation")


def git(*args, data=None):
    return subprocess.run(["git", *args], input=data, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL).stdout


def main():
    check_isolation()
    job = json.load(sys.stdin)
    base = job["base"]
    # Drop even image-level environment before executing checkout-controlled tools.
    os.environ.clear()
    os.environ.update(PATH="/usr/local/bin:/usr/bin:/bin", HOME="/work", TMPDIR="/work",
                      GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null",
                      GIT_AUTHOR_NAME="Flywheel", GIT_AUTHOR_EMAIL="build@invalid",
                      GIT_COMMITTER_NAME="Flywheel", GIT_COMMITTER_EMAIL="build@invalid",
                      GIT_AUTHOR_DATE="2000-01-01T00:00:00Z", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")
    os.mkdir("/work/src")
    os.chdir("/work/src")
    git("init", "--template=")
    git("index-pack", "--stdin", data=base64.b64decode(job["pack"], validate=True))
    Path(".git/shallow").write_text(base + "\n")
    git("checkout", "--detach", base)
    if job.get("memory"):
        Path("/work/reviewer-notes.json").write_text(json.dumps(job["memory"]),encoding="utf-8")
    Path("/work/criteria.json").write_text(json.dumps(job["criteria"]), encoding="utf-8")
    Path("/work/dependencies").write_bytes(base64.b64decode(job["dependencies"], validate=True))
    patch = base64.b64decode(job["patch"], validate=True)
    if patch:
        git("apply", "--binary", "-", data=patch)
    subprocess.run(job["argv"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, check=True)
    git("add", "-A")
    if git("write-tree").strip() == git("rev-parse", base + "^{tree}").strip():
        print(json.dumps({"head_sha": base, "pack": ""}))
        return
    git("-c", "core.hooksPath=/dev/null", "commit", "-m", "Repository build candidate")
    head = git("rev-parse", "HEAD").strip().decode("ascii")
    pack = git("pack-objects", "--stdout", "--revs", data=f"{head}\n^{base}\n".encode())
    if len(pack) > 4 * 1024 * 1024:
        raise ValueError("Candidate exceeds pilot limit")
    print(json.dumps({"head_sha": head, "pack": base64.b64encode(pack).decode("ascii")}))


if __name__ == "__main__":
    main()
