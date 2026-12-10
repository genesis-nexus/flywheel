# Security policy

Flywheel runs agent code, holds provider and repository credentials, and enforces human approval before work is published. We treat reports about any of those boundaries as a priority.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.1.x | Yes |
| Earlier development builds | No |

## Report a vulnerability

Please do **not** open a public issue, discussion or pull request for a security problem.

Report it privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. This creates a private advisory that only the maintainers can see.

Include as much of the following as you can:

- The Flywheel version or commit, platform, and launch options (for example `--copilot-cli` or `--hermes-coding`).
- Which component is affected: hub, local or central console, worker or sandbox, intake, memory, publisher, or the VS Code subscription extension.
- Steps to reproduce, a proof of concept, and the impact you observed.
- Whether the issue needs a non-default configuration, such as a central deployment or a custom adapter.

We aim to acknowledge a report within five business days, agree on a fix and disclosure timeline with you, and credit you in the release notes unless you prefer otherwise.

## In scope

- Escape from the WebAssembly guest, worker container or native build isolation.
- Bypassing authentication, role checks, run ownership or the assigned-reviewer approval step.
- Publishing a pull request or spending budget without the required approval.
- Leaking provider tokens, GitHub or Jira credentials, subscription sessions or session keys to a guest, log, console or another user.
- Injection through intake content (issues, Jira tickets, uploaded files) that results in any of the above.

## Out of scope

- Content that a model produces from a prompt, unless it crosses one of the boundaries above.
- Issues that require an operator to deliberately grant the access in question, such as adding a repository to `FLYWHEEL_EXTENSION_GITHUB_REPOS`.
- Vulnerabilities in third-party services or dependencies with no Flywheel-specific impact. Please report those upstream.

The threat model and isolation design are described in [Runtime security](docs/Runtime-Security.md).
