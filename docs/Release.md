# Building a Flywheel release

The Cargo workspace sets the release version. The package builder reads it directly and records the Git commit in the build log. Candidate builds produce downloadable archives for testing.

## Assemble the release revision

Release branches are named `release/<n>`. For self-build, set the target branch in the [publisher profile](Integrations.md#operator-managed-publisher-profiles) and follow the [release-branch self-build guide](Self-Build.md#run-self-build-against-a-release-branch) to pin the coding revision. Agents open draft PRs only and never merge into a release branch; a person reviews and merges them.

1. Merge the selected feature PRs into `release/<n>`. Update the README and release notes to describe the features in that commit. Record any corporate staging results separately from the local demo.
2. Run the existing test workflow and **Package release candidate** on the final revision. The packaging workflow also runs on PRs that change a launcher or the packaging code. For a manual run, select the release branch in the Actions tab once the workflow exists on the default branch.
3. Download the four workflow artifacts for that revision. Each contains one OS archive and its SHA-256 sidecar. The native test extracts each package into a path containing spaces, launches the consoles, requests a revision, approves the new attempt and checks that the run survives a restart.

| Archive suffix | Build host |
| --- | --- |
| `linux-x64.tar.gz` | Ubuntu 22.04, x86-64 |
| `macos-arm64.tar.gz` | macOS 15, Apple silicon |
| `macos-x64.tar.gz` | macOS 15, Intel |
| `windows-x64.zip` | Windows Server 2022, x86-64 MSVC |

To reproduce a native package locally, start from a clean checkout of the intended commit with Git 2.32+, Rust/Cargo 1.90+ and Python. Run the following commands on that platform. Use `py -3` for Python on Windows.

```sh
python3 scripts/package_release.py --output dist
python3 tests/release_package.py dist
```

The builder packages the runtime, setup guides and compiled executable under `bin/`. The archive smoke test checks its contents, starts both consoles and exercises a review through restart. CI tests and fixtures remain available in a Git checkout. Extract the package in a writable folder for the local workspace. The two launchers also work directly from a source checkout.

## Publish after feature sign-off

Create the annotated tag `v0.1.0` on the tested commit. Draft the release for that tag, attach each platform archive that passed its native smoke test and its checksum file, and verify that the selected tag resolves to the commit used by the successful jobs. Use the README quick start as the installation section. In the notes, describe the user-visible features actually included, the verified platforms, and any live integrations that still need operator qualification. Publish the draft when the release owner is ready.
