# Security policy

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: open the **Security** tab of this repository and choose **Report a vulnerability**. That report stays private between you and the maintainers until a fix is published.

Please do not open a public issue, and do not post details in discussions or pull requests.

You will get an acknowledgement, and we will tell you how we plan to handle the report. If we need more detail, we will ask in the same private report.

## Supported versions

The most recent release gets security fixes. Older releases are not maintained.

## What is in scope

- The hub and worker (`apps/flywheel`, `crates/`), including run state, leases and approvals.
- The worker sandbox and isolation (`runtime/native-build`, `crates/adapters/src/sandbox.rs`), where agent-written code runs.
- The GitHub publisher and the pull request checks.
- Work intake (`intake/`), including the GitHub and Jira connections.
- The model subscription bridge and the editor extension (`desktop/`).
- The shared run store and the memory service (`db/`, `memory/`).

## Trust boundaries worth knowing

Flywheel treats intake content, workflow instructions, model output and guest code as untrusted. A guest receives the current step context and can transform text around one model call; the trusted runtime holds the queue credential and the model credential. The reviewer's decision is recorded as evidence and cannot raise a run's budget or its permissions.

Two operator-set credentials matter most:

- A GitHub token or App used by the publisher. Give it the narrowest repository scope that works, and prefer a short expiry.
- The model connection for a coding agent. It is held on the host, not passed into the worker container.

Do not paste a real token, cookie or session into an issue, a brief or a pull request. If you think one has been committed, report it privately rather than opening a public issue, and rotate it.

## Testing

Do not test against Flywheel instances you do not own, and do not run automated scans that create work for other people's repositories.
