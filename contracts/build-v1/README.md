# Repository build contract v1

Use `flywheel.build.v1` for an explicitly admitted repository build. The wire specification is [messages.schema.json](messages.schema.json) (JSON Schema Draft 2020-12). Transport bindings may return several messages in order. Authenticate each sender and authorize each lookup, replay, receipt and artifact read against the server-side assignment. An identity in a message is a consistency check. Flywheel's text adapter continues to use its existing lease and receipt.

## Admission and identity

The hub mints one opaque operation ID per authorized logical build revision, reserves the maximum cost in integer USD cents, and durably chooses the backend before submission. The full identity is echoed on every message. Submit carries the immutable inputs. A transport retry or replacement attempt uses the original operation, inputs and backend. Changing the authorized inputs requires a new revision and operation. A backend must atomically create or look up by operation ID. On a matching retry it returns the existing acceptance. On reuse with different inputs or digest it returns conflict without disclosing another principal's assignment.

Canonical bytes are UTF-8 JSON with no whitespace, object keys sorted lexicographically, array order preserved and integers in decimal. All schema-defined object keys are ASCII. Encode Unicode scalar values literally, without normalization. Escape quotes and reverse solidus, use the short escapes for backspace, tab, LF, form feed and CR, and lowercase four-digit Unicode escapes for other controls below U+0020. Reject duplicate keys, unpaired surrogates, floating-point values and integers outside the schema bounds. Hash with SHA-256 and prefix the lowercase hex with `sha256:`. The contract digest covers the ordered criteria array (assertion, approved command profile and immutable test-input digest). The input digest covers the entire `inputs` object, including the contract digest, pinned runtime, destination, evidence audience and budget. A command profile ID must resolve to an immutable operator-approved version. Git SHAs in this pilot are 40 lowercase hex digits. Synthetic hashes in examples identify fixture content only.

## Authority, replay and cancellation

| Exchange | Observable behavior |
| --- | --- |
| Submit / accepted | The hub verifies the echoed identity and records the accepted backend. A timeout initiates lookup at that backend. An authenticated unknown result allows idempotent resubmission of the original request there. |
| Lookup / lookup_result | Supply the last durably applied sequence, initially zero. The reply advertises the active attempt and a snapshot watermark, then replays ordered events after the cursor through that watermark. Resume after the last contiguous commit on disconnect. A watermark alone cannot complete a stream. |
| Progress | Sequence starts at one and spans all attempts for an operation. Only the backend can issue a higher attempt fence. The backend rejects new events from replaced workers. Previously committed events retain their original fence on authenticated replay. The consumer must verify historical replay against backend order before advancing to the current fence. |
| Cancel / cancel_ack | Route cancellation to the original authority, including after submission timeout. Repeating cancel is idempotent. A stopping acknowledgment precedes a cancelled outcome. After publish intent, reconcile any external effects first. An already finished build retains its observed result. |

| Response code | Consumer action |
| --- | --- |
| duplicate | Identical committed sequence and payload. Acknowledge the existing cursor and avoid a second effect or charge. |
| conflict | Conflicting payload at an existing sequence, or operation ID reused with other frozen inputs. Stop and investigate. |
| stale | Reject a fenced writer. Refresh the assignment and cursor. |
| gap | Request replay after the last contiguous sequence. Keep the business run open. |
| unknown | No authorized assignment is visible. Use zero for an undisclosed cursor. |
| unsupported | No supported version for the requested operation. Refuse admission. A receiver that recognizes the v1 envelope can use this v1 response for negotiation. |

## Proof, delivery and accounting

1. Report the current proposed Git head in progress. The validator uses a fresh checkout, identical test inputs and each admitted profile. For every criterion it binds the exact base, head, contract digest, assertion, exit statuses and redacted log digest. Verified defect proof requires the expected assertion on base with a failing exit and a passing exit on head. A changed head invalidates every proof and reviewer decision for the old head. The hub must compare the current head again before using a decision.
2. The trusted publisher persists one intent before external effects. The destination contains repository, pinned base ref/SHA, proposed head ref/SHA and expected prior head (`null` means the branch must be absent). Serialize by repository and target branch. A lost response requires observation of that same destination. Never overwrite a conflicting head.
3. Record the branch and draft PR effects separately. Confirm the push first. Identify the draft by repository, both refs, expected SHAs and operation marker. Confirm its open/draft state with the provider. Only a confirmed PR receipt has a positive PR number. Conflicting or unresolved observations carry an operator action. The backend emits new receipt events after reconciliation. Replaying a receipt has no external effect.
4. Usage reports are cumulative per operation across all attempts. A report ID identifies immutable content. Apply only the increment above the previously applied total and settle once. Keep the outstanding reservation or liability until authoritative final usage or operator reconciliation. A business outcome alone cannot release unknown spend.
5. `no_change`, `cancelled`, `failed` and `verified_draft_pr` end backend execution. `awaiting_reconciliation` is an open delivery state that can receive more receipts. A verified draft requires the current proof and confirmed effect receipts. The hub owns final business completion and the authorized human decision.

## Fixtures and worked retry

Read [retry-exchange.json](examples/retry-exchange.json) in array order. The accepted response represents the backend's durable result even when its client loses the response. Lookup at cursor 0 finds the same assignment. Sequence 4 confirms the push. The provider creates draft 12 but the publisher loses the response. Sequences 5–6 record uncertainty. Lookup after 4 advertises watermark 6 and repeats events 5–6 verbatim. A lookup at the provider then confirms draft 12 at sequence 7. Sequence 8 reports a final cumulative 24 cents. Sequence 9 reports the verified draft. These are fixture observations.

[Other outcomes](examples/other-outcomes.json) and [protocol responses](examples/responses.json) cover alternate exchanges. The [owner card schema](owner-view.schema.json) and [four projections](examples/owner-views.json) bind the source, criteria, destination audience, spend, proof and decision to an owner. A confirmed draft awaiting a decision appears in In review. After approval it appears in Done. Unknown delivery and changed heads appear in Blocked with an action. The hub must authorize the owner and produce a separate current-evidence-only projection for an assigned reviewer.

Run `python3 tests/build_contract.py` from the repository root. [The legacy fixture](examples/legacy-text-receipt.json) uses the existing engine Receipt and Artifact field names, including an omitted optional repository.
