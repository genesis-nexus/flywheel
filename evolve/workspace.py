"""Pinned source snapshots and fresh, offline processes for workflow experiments."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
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


CPU_CONTROLS = ("cpuset", "cpus", "none")
EMPTY_TAR = b"\0" * 1024  # two zero blocks: a valid archive with no members


def _cpu_args(control):
    """The container arguments for one CPU control, cheapest guarantee first."""
    return {"cpuset": ["--cpuset-cpus=0"], "cpus": ["--cpus=1"], "none": []}[control]


def _container_args(engine, image, name, argv, control, *, stream):
    """The container command for one run, with the same isolation whether or not input streams.

    The probe that picks the CPU control runs this same argv with `stream=False`, so it starts
    a container with the flags the real launch uses. A probe with a weaker flag set can pass
    where the real launch refuses, which is worse than no probe at all.
    """
    entry = ('tar -xf - || exit 125; exec "$@"', "run") if stream else ('exec "$@"', "run")
    return [engine, "run", "--rm", "--pull=never", "--init", "--name", name, "-i",
            "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--pids-limit=128", "--memory=1g", *_cpu_args(control), "--user=65532:65532",
            "--tmpfs=/tmp:rw,size=256m,mode=1777", "--tmpfs=/work:rw,size=512m,mode=1777",
            "--env=HOME=/tmp", "--env=PYTHONDONTWRITEBYTECODE=1", "--workdir=/work",
            "--entrypoint=/bin/sh", image, "-c", *entry, *argv]


def cpu_control(engine, image):
    """Which CPU control this engine actually accepts, or None when it cannot run at all.

    Rootless podman refuses --cpuset-cpus when the cpuset controller is not delegated to the
    user, and a container that cannot pin a core is still a usable container. Probe once, in
    order, and keep the first control the engine accepts: pinning a core, then a one-CPU quota,
    then no CPU control. The chosen control is recorded with every result, so a run states the
    instrument it ran on rather than assuming one.
    """
    for control in CPU_CONTROLS:
        command = _container_args(engine, image, "flywheel-probe-" + uuid.uuid4().hex,
                                  ["true"], control, stream=True)
        try:
            # Feed the same tar step a real, empty archive: a probe that skips it passes on an
            # image without tar and then fails every trial with exit 125.
            done = subprocess.run(command, input=EMPTY_TAR, timeout=120,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode == 0:
            return control
    return None


def engine_for(image, prefer=None, run=False):
    """The container engine that can use this image, or None when none can.

    The tests ask for this rather than assuming docker: a podman-only host should run the
    container-backed cases on podman, and a host that can neither inspect nor start a
    container with the image should skip with a reason instead of failing on an engine it
    never had. `run=True` also starts one throwaway container, because an engine can see an
    image and still refuse to run it (a rootless runtime without the cpuset controller, for
    example).
    """
    for engine in (prefer or os.environ.get("FLYWHEEL_EVOLVE_ENGINE"), "docker", "podman"):
        if not engine or shutil.which(engine) is None:
            continue
        try:
            inspected = subprocess.run([engine, "image", "inspect", image], timeout=120,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            continue
        if not inspected:
            continue
        # A container the engine can start is what makes it usable, and the CPU control is
        # whatever the engine accepts: cpuset, then a quota, then none.
        if not run or cpu_control(engine, image) is not None:
            return engine
    return None


class Sandbox:
    def __init__(self, image, engine="docker"):
        if engine not in ("docker", "podman") or not isinstance(image, str) or not re.fullmatch(
                r"(?:[a-zA-Z0-9][\w./:-]*@)?sha256:[0-9a-f]{64}", image):
            raise ValueError("Supply a local --image pinned by sha256 digest or image ID")
        self.engine, self.image = engine, image
        subprocess.run([engine, "image", "inspect", image], check=True, timeout=30,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.cpu = cpu_control(engine, image)
        if self.cpu is None:
            raise ValueError(f"{engine} cannot start a container with {image}")
        self.instrument = dict(engine=engine, cpu_control=self.cpu)

    def args(self, name, argv):
        """The container command for one run, with the CPU control this engine accepted."""
        return _container_args(self.engine, self.image, name, argv, self.cpu, stream=True)

    def __call__(self, root, argv, timeout):
        if not argv or not isinstance(argv, list) or not all(isinstance(a, str) and "\0" not in a for a in argv):
            raise ValueError("Invalid container command")
        name = "flywheel-trial-" + uuid.uuid4().hex
        args = self.args(name, argv)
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
