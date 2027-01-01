"""Pinned source snapshots and fresh, offline processes for workflow experiments."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import threading
import uuid


def git(repo, *args, data=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS="1",
               GIT_ALLOW_PROTOCOL="", GIT_ATTR_NOSYSTEM="1")
    return subprocess.run(["git", "-C", str(repo), *args], env=env, input=data, capture_output=True,
                          timeout=60, check=True).stdout


def revision(repo, ref):
    sha = git(repo, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}").decode().strip()
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Expected a Git commit")
    return sha


def relative(root, path):
    if (not isinstance(path, str) or not path or "\\" in path or "\x00" in path
            or any(p in ("", "..", ".", ".git") for p in path.split("/"))):
        raise ValueError(f"Unsafe repository path {path!r}")
    file = root / path
    if file.resolve() != root.resolve() / path:
        raise ValueError(f"Symlink in repository path {path!r}")
    return file


@contextmanager
def snapshot(repo, sha):
    """Git objects only. No working changes, credentials, ignored files or .git."""
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("Snapshot needs a full revision")
    # git archive obeys export-ignore, which intentionally excludes verifier tests.
    with tempfile.TemporaryDirectory(prefix="flywheel-tree-") as tmp:
        root = Path(tmp).resolve()
        entries = []
        for row in git(repo, "ls-tree", "-rz", sha).split(b"\0")[:-1]:
            header, name = row.split(b"\t", 1)
            mode, _, blob = header.split()
            if mode not in (b"100644", b"100755"):
                raise ValueError(f"Unsupported link or special file in snapshot: {name!r}")
            entries.append((relative(root, name.decode()), mode, blob))
        import io
        stream = io.BytesIO(git(repo, "cat-file", "--batch", data=b"".join(t[2]+b"\n" for t in entries)))
        for path, mode, blob in entries:
            oid, kind, size = stream.readline().split()
            if oid != blob or kind != b"blob":
                raise ValueError("Git returned a different tree object")
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("xb") as output:
                output.write(stream.read(int(size)))
            if stream.read(1) != b"\n":
                raise ValueError("Incomplete Git object")
            if mode == b"100755":
                path.chmod(0o755)
        yield root


def _drain(stream, data):
    with stream:
        while chunk := stream.read(65536):
            data.extend(chunk[:max(0, 1048577 - len(data))])


class Sandbox:
    def __init__(self, image, engine="docker"):
        if engine not in ("docker", "podman") or not isinstance(image, str) or not re.fullmatch(
                r"(?:[a-zA-Z0-9][\w./:-]*@)?sha256:[0-9a-f]{64}", image):
            raise ValueError("Supply a local --image pinned by sha256 digest or image ID")
        self.engine, self.image = engine, image
        subprocess.run([engine, "image", "inspect", image], check=True, timeout=30,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)

    def __call__(self, root, argv, timeout):
        if not argv or not isinstance(argv, list) or not all(isinstance(a, str) and "\0" not in a for a in argv):
            raise ValueError("Invalid container command")
        name = "flywheel-trial-" + uuid.uuid4().hex
        args = [self.engine, "run", "--rm", "--pull=never", "--init", "--name", name, "-i",
                "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=128", "--memory=1g", "--cpuset-cpus=0", "--user=65532:65532",
                "--tmpfs=/tmp:rw,size=256m,mode=1777", "--tmpfs=/work:rw,size=512m,mode=1777",
                "--env=HOME=/tmp", "--env=PYTHONDONTWRITEBYTECODE=1", "--workdir=/work",
                "--entrypoint=/bin/sh", self.image, "-c", 'tar -xf - || exit 125; exec "$@"', "run", *argv]
        # Stream a copy into tmpfs. There is no host volume for a candidate to modify.
        with tempfile.TemporaryFile() as data:
            def regular(member):
                if not (member.isfile() or member.isdir()):
                    raise ValueError("Sandbox input contains a link or special file")
                if ".git" in Path(member.name).parts:
                    return None
                return member

            with tarfile.open(fileobj=data, mode="w") as archive:
                for path in sorted(Path(root).iterdir()):
                    archive.add(path, arcname=path.name, filter=regular)
            data.seek(0)
            out, err = bytearray(), bytearray()
            with subprocess.Popen(args, stdin=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                readers = [threading.Thread(target=_drain, args=pair) for pair in ((proc.stdout, out), (proc.stderr, err))]
                for reader in readers:
                    reader.start()
                try:
                    status = proc.wait(timeout=timeout)
                except BaseException:
                    proc.kill()
                    subprocess.run([self.engine, "rm", "-f", name], capture_output=True, timeout=15)
                    raise
                finally:
                    for reader in readers:
                        reader.join()
        if max(len(out), len(err)) > 1048576:
            raise RuntimeError("Sandbox output exceeded 1 MiB")
        if status in (125, 126, 127):
            raise RuntimeError(f"Container failed ({status}): {err.decode(errors='replace')[-600:]}")
        return subprocess.CompletedProcess(argv, status, out.decode(errors="replace"), err.decode(errors="replace"))
