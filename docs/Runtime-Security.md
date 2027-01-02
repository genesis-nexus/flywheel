# Runtime security and deployment

Flywheel runs the workflow state machine in the hub. A separately authenticated worker claims one agent step at a time. The same worker binary and OCI image run on a developer machine and on AWS. The sandboxed adapter handles model-assisted text steps. Native CLI fixtures, custom HTTP integrations and services operated outside Flywheel have separate trust requirements.

## Isolation decision

Treat intake data, workflow instructions, model output and guest code as untrusted. An operator chooses the adapter implementation, module digest, model endpoint, credential and price. A workflow author chooses a registered name within the step budget. The hub stores the adapter tariffs. The trusted runtime holds its own queue credential and the model credential. A guest receives the current step context and can transform text before and after one model call.

| Pattern studied | Boundary and trade-off | Flywheel decision |
| --- | --- | --- |
| Agent and credential sidecar in one ECS task | Sidecars simplify transport and telemetry. Containers in a Fargate task share a network namespace and task IAM identity. Loopback alone cannot authorize an agent. | Keep the provider connection in the trusted worker. Give the guest zero network imports. Separate owners into distinct workers and tasks. [AWS Fargate security](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-security-considerations.html) |
| Import-free WebAssembly inside an OCI runtime | Host imports determine which capabilities a guest can invoke. Runtime bugs, resource exhaustion and sensitive data deliberately supplied in a prompt remain relevant. | Use fresh guest processes, explicit data inputs, a verified module digest, bounded output and a deadline. Reuse this implementation on local and cloud. [WebAssembly security model](https://webassembly.org/docs/security/) |
| Rootless Docker with gVisor | Rootless mode reduces daemon and container privileges. gVisor mediates system calls and has a compatibility cost for native agents. | Use a restricted container locally. Consider gVisor for a future native tool lane after testing each CLI and its file and network requirements. [Docker rootless mode](https://docs.docker.com/engine/security/rootless/) · [gVisor architecture](https://gvisor.dev/docs/architecture_guide/intro/) |
| Per-session microVM | AgentCore gives each session its own microVM and can preserve state within a session. This suits stateful native tools. | Fargate runs one claimed step per task now. AgentCore is a candidate when a workflow needs a shell, checkout or long-lived tool session. [AgentCore session isolation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-sessions.html) |
| Managed container jobs on GCP | Cloud Run isolates instances and supports a container job execution model. | A future dispatcher can submit the same one-shot worker image. Provision a distinct owner and pool credential before adding a GCP target. [Cloud Run security](https://cloud.google.com/run/docs/securing/security) |

## What crosses the boundary

| Principal | Authority |
| --- | --- |
| Human session | Launch subject to role and budget. Read the signed-in owner's run history, outcomes, intake cards and source receipts in either console. |
| Assigned reviewer | Read the open approval brief, current attempt evidence and grade. Decide once against the current attempt and cursor. Historical runs remain owner-scoped for all roles. |
| Hub | Authenticate, authorize, admit work, reserve budget, issue leases, collect receipts and advance workflows. It can start with just adapter names and tariffs. |
| Worker supervisor | Poll one owner and execution target, invoke a configured provider, validate artifacts and submit the receipt against the matching lease. |
| WebAssembly guest | Transform UTF-8 input in linear memory. The application supplies zero host functions, WASI imports, file mounts, sockets, environment or tools. |
| Intake service | Use source credentials to read the selected feed and admit work. Local editors configure GitHub and Jira Cloud for their own sources. Organization-managed credentials come from the operator. Run output has no authority to update the original feed. |

Each guest phase starts with fresh memory. The module exports memory and two functions, `prepare(length) -> length` and `finish(length) -> length`. Bytes start at offset zero. The supervisor verifies SHA-256 before instantiation. It bounds module size at 1 MiB, input at 120,000 bytes, output at 32,000 bytes, each linear memory at 32 pages and execution at three seconds per phase. The OCI memory, PID and CPU limits also apply. The supervisor issues one completion request per execution with a fixed model, step instruction, bounded response and 1,200 output tokens. Provider URLs come from the operator registry and redirects are disabled. Provider keys and lease IDs stay outside the guest.

The reference guest passes through text. It has no repository checkout, write tool or PR publisher. An HTTP adapter is a trusted external integration. Its deployment is responsible for isolating native tools. The development launcher's host CLI and browser fixtures require explicit opt-in and trusted inputs. A model can disclose any data deliberately supplied to its configured provider. Choose the provider according to the intake data’s audience.

## Run locally against a cloud model

1. Start both consoles and register the sandbox adapter with `python3 scripts/dev.py --adapters runtime/adapters.json`. The launcher generates separate human and worker credentials and starts independent demo workers. For a shared hub, add a catalog entry such as `"sandbox-model": {"charge_cents": 1}` and provision a distinct random local worker token for the owner.
2. Set `FLYWHEEL_CENTRAL_URL` to the HTTPS hub origin reachable from the container, `FLYWHEEL_WORKER_TOKEN` to that owner's local worker token (the development credential named `runner`), and `FLYWHEEL_MODEL_KEY` to a restricted provider key. Keep these out of source control. For a loopback hub on Linux, host networking is an alternative as shown below. Configure rootless Docker where supported.
3. Run `docker compose -f runtime/compose.yaml up --build`. The container runs non-root with a read-only filesystem, dropped capabilities and explicit resource limits. It publishes no port and mounts no workspace or Docker socket.
4. In either UI choose **Customize**, select the agent step, choose **sandbox-model**, and set both its step ceiling and the workflow budget to at least one cent. Save the workflow. Under **Configure run**, choose **My local runner**. **Runs** in either UI shows the owner's resulting artifact. The configured charge is a Flywheel admission tariff. Set actual provider spending limits independently.

For a Linux developer connecting only to a loopback hub, use the same image with host networking. The guest still has zero network imports. The trusted supervisor can reach the host network.

```sh
docker build -f infra/fargate/Dockerfile -t flywheel-runtime .
docker run --rm --init --network host --user 65532:65532 --read-only \
  --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 512m --cpus 1 \
  -e FLYWHEEL_CENTRAL_URL=http://127.0.0.1:7400 -e FLYWHEEL_WORKER_TOKEN \
  -e FLYWHEEL_MODEL_KEY flywheel-runtime runtime
```

To change providers or guest code, build the operator registry and verified module into the image. The sample uses an OpenAI-compatible endpoint. A central pool can use the same image with the owner's `central_token` and the `runtime` command. The raw local UI server only forwards authenticated human requests. Start a separate runtime process when upgrading a manually configured installation. The development launcher updates its credential file automatically. Existing run IDs, owner fields, target names and receipts remain usable.

## AWS operation and scale

Build the same image, publish to ECR, and pin its digest in `infra/fargate/task-definition.example.json`. Configure one task definition and cloud token per owner, a private subnet, a worker security group with no inbound rules, and a controlled outbound path to the hub and approved provider. A security group alone cannot allowlist a public provider by DNS name. Use an egress proxy or firewall for that policy. The task execution role needs access to pull its image, write its logs and retrieve the specific worker and provider secrets. The task definition omits an application IAM role. Restrict the dispatcher's RunTask and PassRole permissions to its cluster, task definition and execution role. [ECS execution role](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/task_execution_IAM_role.html)

The existing dispatcher reads owner-scoped demand and starts a task for each eligible step, within its per-pass dispatch limit. The task receives a run ID, claims work transactionally, submits a lease-bound receipt and exits. Additional workers can compete for the same owner's queue. Set the user's `max_active_steps` to limit concurrent leased steps across all pools. The default is four and zero pauses new claims. The hub checks capacity in the same transaction as the lease and reports demand up to the available slots. A stale receipt cannot advance a later attempt. A lost lease fails the step and retains the reservation for reconciliation. This prevents automatic replay of ambiguous external work. The built-in Hermes coding and PR review steps only return an artifact, so the hub queues one more attempt when their worker is lost before its time limit.

The hub uses SQLite WAL with one authoritative writer. Runtime capacity can grow independently. Before running multiple active control-plane replicas, move claims, reservations, decisions and the intake outbox to a shared transactional database, preserve uniqueness and owner predicates, and test concurrent failover. Production deployment also needs workload identity or rotating credentials, a physical fleet quota for tasks starting before lease acquisition, provider billing reconciliation and an audit log outside the worker trust domain. The current bearer credentials are scoped by owner and pool. Rotate through hub configuration and worker redeployment. A compromise of the supervisor or OCI host can expose that owner's runtime and provider credentials.

## Verification

The test suite exercises owner isolation through both APIs, assigned review decisions, the container's one-shot worker contract, stable history cursors, source provenance checks and a sandboxed completion against a fixture provider. Run `python tests/sandbox.py` with Node 24 to exercise guest restrictions independently. Live AWS networking, IAM, commercial provider billing and tenant isolation under production load require deployment testing.
