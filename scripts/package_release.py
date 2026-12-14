"""Package the native binary and its runtime files from one committed revision."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = {
    "x86_64-unknown-linux-gnu": "linux-x64",
    "aarch64-apple-darwin": "macos-arm64",
    "x86_64-apple-darwin": "macos-x64",
    "x86_64-pc-windows-msvc": "windows-x64",
}
PACKAGE_PATHS = (
    "README.md", "VERSION", "run.sh", "run.cmd", "flywheel", "flywheel.cmd", "cli",
    "scripts/dev.py", "scripts/check_build_setup.py",
    "scripts/preview.py", "scripts/setup.py", "scripts/install.sh", "examples", "templates", "db", "desktop", "docs", "enterprise",
    "infra", "intake", "memory", "runner", "runtime", "ui", "contracts", "benchmarks",
    "apps/flywheel/src/identity/README.md", "apps/flywheel/src/pr_checks",
    "apps/flywheel/src/repository_build/*.py", "crates/adapters/src/build_delivery/*.py",
    ":(exclude)*.rs", ":(exclude)docs/Release.md",
)


def output(*args):
    return subprocess.check_output(args, cwd=ROOT, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expect-target", choices=PLATFORMS, help="Check the runner's native target before building")
    args = parser.parse_args()
    if output("git", "status", "--porcelain", "--untracked-files=no"):
        parser.error("Commit tracked changes before packaging the release revision")
    host = next(line.split()[1] for line in output("rustc", "-vV").splitlines() if line.startswith("host:"))
    if host not in PLATFORMS or (args.expect_target and args.expect_target != host):
        parser.error(f"Unexpected native Rust target {host}")
    metadata = json.loads(output("cargo", "metadata", "--locked", "--no-deps", "--format-version=1"))
    version = next(p["version"] for p in metadata["packages"] if p["name"] == "flywheel")
    subprocess.run(["cargo", "build", "--release", "--locked", "--target", host, "-p", "flywheel"], cwd=ROOT, check=True)
    windows = host == "x86_64-pc-windows-msvc"
    binary = Path(metadata["target_directory"]) / host / "release" / ("flywheel.exe" if windows else "flywheel")
    name = f"flywheel-{version}-{PLATFORMS[host]}"
    folder = args.output.resolve()
    folder.mkdir(parents=True, exist_ok=True)
    archive = folder / (name + (".zip" if windows else ".tar.gz"))
    subprocess.run(["git", "archive", "-o", str(archive), "--prefix=" + name + "/bin/",
                    "--add-file=" + binary.as_posix(), "--prefix=" + name + "/", "HEAD", "--", *PACKAGE_PATHS],
                   cwd=ROOT, check=True)
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()
    (folder / (archive.name + ".sha256")).write_bytes(f"{checksum}  {archive.name}\n".encode("ascii"))
    print(f"Built {archive.name} from {output('git', 'rev-parse', 'HEAD')}")


if __name__ == "__main__":
    main()
