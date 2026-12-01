//! Transactional repository-build ledger. The caller authenticates the event source.
use super::{available_slots, load, Store};
use crate::config::User;
use anyhow::{anyhow, bail, ensure, Context, Result};
use flywheel_engine::{Run, Status, Step};
use ring::digest::{digest, SHA256};
use rusqlite::{params, Connection, OptionalExtension, Transaction, TransactionBehavior};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;

pub(super) fn migrate(db: &mut Connection) -> Result<()> {
    let tx = db.transaction_with_behavior(TransactionBehavior::Immediate)?;
    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS build_assignments (
           operation TEXT PRIMARY KEY NOT NULL, owner TEXT NOT NULL, run_id TEXT NOT NULL,
           cursor INTEGER NOT NULL, run_attempt INTEGER NOT NULL, source_id TEXT NOT NULL,
           source_revision TEXT NOT NULL, step_id TEXT NOT NULL, submission TEXT NOT NULL,
           committed INTEGER NOT NULL CHECK(committed >= 0), state TEXT NOT NULL,
           UNIQUE(run_id,cursor,run_attempt), UNIQUE(owner,source_id,source_revision,step_id)
         );
         CREATE INDEX IF NOT EXISTS build_owner ON build_assignments(owner);
         CREATE TABLE IF NOT EXISTS build_events (
           operation TEXT NOT NULL, seq INTEGER NOT NULL, payload TEXT NOT NULL,
           PRIMARY KEY(operation,seq)
         );",
    )?;
    tx.commit()?;
    Ok(())
}

pub(super) fn available_budget(tx: &Transaction<'_>, user: &User, run: &Run) -> Result<u64> {
    let (owner_used, run_used): (u64, u64) = tx.query_row(
        "SELECT coalesce(sum(committed),0),coalesce(sum(CASE WHEN run_id=?2 THEN committed END),0)
         FROM (SELECT id AS run_id,committed FROM runs WHERE owner=?1
               UNION ALL SELECT run_id,committed FROM build_assignments WHERE owner=?1)",
        params![user.id, run.id],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )?;
    Ok(u64::from(user.budget_cents)
        .saturating_sub(owner_used)
        .min(u64::from(run.workflow.budget_cents).saturating_sub(run_used)))
}

#[derive(Debug, Clone, PartialEq, Eq, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Identity {
    pub operation_id: String,
    pub input_digest: String,
    pub principal: String,
    pub repository: String,
    pub backend_id: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Authority {
    Native,
    Delegated,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EventSource {
    /// Trusted native supervisor holding the current fenced worker lease.
    NativeWorker,
    /// The assigned backend's authenticated, ordered journal.
    DelegatedJournal,
    /// Trusted observer of existing effects and spend; cannot execute work.
    Reconciler,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Recovery {
    Wait,
    Resume(u64),
    Poll { after_seq: u64 },
    Reconcile,
    Finished,
}

#[derive(Debug)]
pub struct Admission {
    pub created: bool,
    pub state: BuildState,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct BuildState {
    pub identity: Identity,
    pub authority: Authority,
    pub attempt: u64,
    pub last_seq: u64,
    pub deadline: u64,
    pub cancellation: Option<String>,
    pub cancel_ack: Option<String>,
    pub intent: Option<Value>,
    pub receipts: BTreeMap<String, Value>,
    pub outcome: Option<String>,
    pub budget_cents: u32,
    pub reported_cents: u32,
    pub final_usage: bool,
    pub head_sha: Option<String>,
    inputs: Value,
    reports: BTreeMap<String, (u32, bool)>,
    proofs: BTreeMap<String, Value>,
    non_replayable: bool,
    observed_attempt: u64,
    observed_seq: u64,
}

impl BuildState {
    pub fn committed_cents(&self) -> u32 {
        if self.final_usage {
            self.reported_cents
        } else {
            self.budget_cents
        }
    }
    pub fn terminal(&self) -> bool {
        self.outcome
            .as_deref()
            .is_some_and(|s| s != "awaiting_reconciliation")
    }
}

fn field<'a>(value: &'a Value, name: &str) -> Result<&'a str> {
    value[name]
        .as_str()
        .filter(|s| !s.is_empty())
        .with_context(|| format!("Missing {name}"))
}

fn canonical_digest(value: &Value) -> Result<String> {
    // FW01 inputs use ASCII object keys, strings and unsigned integers.
    let mut canonical = value.clone();
    canonical.sort_all_objects();
    let bytes = serde_json::to_vec(&canonical)?;
    Ok(format!(
        "sha256:{}",
        digest(&SHA256, &bytes)
            .as_ref()
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
    ))
}

fn read_state(tx: &Transaction<'_>, id: &Identity) -> Result<BuildState> {
    let raw: String = tx
        .query_row(
            "SELECT state FROM build_assignments WHERE operation=? AND owner=?",
            params![id.operation_id, id.principal],
            |row| row.get(0),
        )
        .optional()?
        .context("Build unavailable")?;
    let state: BuildState = serde_json::from_str(&raw)?;
    ensure!(&state.identity == id, "Build identity conflict");
    Ok(state)
}

fn save_state(tx: &Transaction<'_>, state: &BuildState) -> Result<()> {
    tx.execute(
        "UPDATE build_assignments SET state=?,committed=? WHERE operation=?",
        params![
            serde_json::to_string(state)?,
            state.committed_cents(),
            state.identity.operation_id
        ],
    )?;
    Ok(())
}

impl Store {
    /// Admit an authorized, schema-validated FW01 submit. The hub selects authority and expiry.
    /// Repeating the same request returns its durable assignment without refreshing its lease.
    pub fn admit_build(
        &self,
        user: &User,
        authority: Authority,
        submission: &Value,
        deadline: u64,
    ) -> Result<Admission> {
        ensure!(
            submission["protocol"] == "flywheel.build.v1" && submission["kind"] == "submit",
            "Unsupported build submit"
        );
        let id: Identity = serde_json::from_value(submission["identity"].clone())?;
        let inputs = &submission["inputs"];
        ensure!(
            user.id == id.principal
                && inputs["principal"] == id.principal
                && inputs["repository"] == id.repository
                && inputs["backend_id"] == id.backend_id
                && inputs["evidence_audience"]["owner"] == id.principal,
            "Build identity mismatch"
        );
        ensure!(
            canonical_digest(inputs)? == id.input_digest
                && canonical_digest(&inputs["criteria"])? == inputs["contract_digest"],
            "Build digest mismatch"
        );
        let budget: u32 = serde_json::from_value(inputs["budget_cents"].clone())?;
        self.tx(|tx| {
            let existing: Option<String> = tx
                .query_row(
                    "SELECT submission FROM build_assignments WHERE operation=? AND owner=?",
                    params![id.operation_id, user.id],
                    |row| row.get(0),
                )
                .optional()?;
            if let Some(raw) = existing {
                ensure!(
                    serde_json::from_str::<Value>(&raw)? == *submission,
                    "Conflicting build submit"
                );
                let state = read_state(tx, &id)?;
                ensure!(state.authority == authority, "Execution authority conflict");
                return Ok(Admission {
                    created: false,
                    state,
                });
            }
            ensure!(available_slots(tx, user)? > 0, "No available worker slot");
            let run = load(tx, field(inputs, "run_id")?)?;
            ensure!(
                run.owner == user.id
                    && inputs["evidence_audience"]["reviewer"] == run.reviewer
                    && run.status == Status::Queued
                    && run.lease.is_none(),
                "Build run unavailable"
            );
            let Some(Step::Agent { ceiling_cents, .. }) = run.workflow.steps.get(run.cursor) else {
                bail!("Expected executable step")
            };
            ensure!(
                budget <= *ceiling_cents && u64::from(budget) <= available_budget(tx, user, &run)?,
                "Insufficient build allowance"
            );
            let state = BuildState {
                identity: id,
                authority,
                attempt: if authority == Authority::Native { 1 } else { 0 },
                last_seq: 0,
                deadline,
                cancellation: None,
                cancel_ack: None,
                intent: None,
                receipts: BTreeMap::new(),
                outcome: None,
                budget_cents: budget,
                reported_cents: 0,
                final_usage: false,
                head_sha: None,
                inputs: inputs.clone(),
                reports: BTreeMap::new(),
                proofs: BTreeMap::new(),
                non_replayable: false,
                observed_attempt: 0,
                observed_seq: 0,
            };
            tx.execute(
                "INSERT INTO build_assignments(
                    operation,owner,run_id,cursor,run_attempt,source_id,source_revision,
                    step_id,submission,committed,state) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                params![
                    state.identity.operation_id,
                    user.id,
                    run.id,
                    run.cursor,
                    run.attempt,
                    field(inputs, "source_id")?,
                    field(inputs, "source_revision")?,
                    field(inputs, "step_id")?,
                    serde_json::to_string(submission)?,
                    budget,
                    serde_json::to_string(&state)?
                ],
            )?;
            Ok(Admission {
                created: true,
                state,
            })
        })
    }

    /// Resolve the original assignment from the durable intake identity on restart.
    pub fn lookup_build(
        &self,
        owner: &str,
        source_id: &str,
        revision: &str,
        step: &str,
    ) -> Result<Option<BuildState>> {
        self.tx(|tx| {
            let raw: Option<String> = tx.query_row(
                "SELECT state FROM build_assignments WHERE owner=? AND source_id=? AND source_revision=? AND step_id=?",
                params![owner, source_id, revision, step],
                |r| r.get(0),
            ).optional()?;
            raw.map(|s| Ok(serde_json::from_str(&s)?)).transpose()
        })
    }

    pub fn build_state(&self, id: &Identity) -> Result<BuildState> {
        self.tx(|tx| read_state(tx, id))
    }

    pub fn build_events(&self, id: &Identity, after_seq: u64, limit: u32) -> Result<Vec<Value>> {
        self.tx(|tx| {
            read_state(tx, id)?;
            let mut stmt = tx.prepare(
                "SELECT payload FROM build_events WHERE operation=? AND seq>? ORDER BY seq LIMIT ?",
            )?;
            let rows = stmt.query_map(params![id.operation_id, after_seq, limit], |r| {
                r.get::<_, String>(0)
            })?;
            rows.map(|r| Ok(serde_json::from_str(&r?)?)).collect()
        })
    }

    pub fn cancel_build(&self, id: &Identity, reason: &str) -> Result<()> {
        self.tx(|tx| {
            let mut s = read_state(tx, id)?;
            ensure!(!reason.is_empty(), "Missing cancel reason");
            if !s.terminal() && s.cancellation.is_none() {
                s.cancellation = Some(reason.into());
            }
            save_state(tx, &s)
        })
    }

    /// Set before a native effect that cannot be retried safely, even if its response is lost.
    pub fn fence_build_effect(&self, id: &Identity, attempt: u64, now: u64) -> Result<()> {
        self.tx(|tx| {
            let mut s = read_state(tx, id)?;
            s.check_worker(attempt, now)?;
            ensure!(
                s.cancellation.is_none() && !s.terminal(),
                "Execution stopped"
            );
            s.non_replayable = true;
            save_state(tx, &s)
        })
    }

    pub fn renew_build(&self, id: &Identity, attempt: u64, now: u64, deadline: u64) -> Result<()> {
        self.tx(|tx| {
            let mut s = read_state(tx, id)?;
            s.check_worker(attempt, now)?;
            ensure!(
                !s.terminal() && deadline >= s.deadline,
                "Invalid lease renewal"
            );
            s.deadline = deadline;
            save_state(tx, &s)
        })
    }

    /// Record an authenticated delegated acceptance/lookup watermark. Missing events still require replay.
    pub fn observe_build(
        &self,
        id: &Identity,
        attempt: u64,
        last_seq: u64,
        deadline: u64,
    ) -> Result<()> {
        self.tx(|tx| {
            let mut s = read_state(tx, id)?;
            ensure!(
                s.authority == Authority::Delegated
                    && attempt > 0
                    && attempt >= s.observed_attempt
                    && last_seq >= s.observed_seq
                    && last_seq >= s.last_seq,
                "Stale observation"
            );
            s.observed_attempt = attempt;
            s.observed_seq = last_seq;
            s.deadline = deadline;
            if last_seq == s.last_seq {
                s.attempt = attempt;
            }
            save_state(tx, &s)
        })
    }

    pub fn recover_build(&self, id: &Identity, now: u64, new_deadline: u64) -> Result<Recovery> {
        self.tx(|tx| {
            let mut s = read_state(tx, id)?;
            if s.terminal() && s.final_usage {
                return Ok(Recovery::Finished);
            }
            if s.terminal() && s.authority == Authority::Native {
                return Ok(Recovery::Reconcile);
            }
            if now < s.deadline {
                return Ok(Recovery::Wait);
            }
            if s.authority == Authority::Delegated {
                return Ok(Recovery::Poll {
                    after_seq: s.last_seq,
                });
            }
            if s.cancellation.is_some() || s.intent.is_some() || s.non_replayable || s.final_usage {
                return Ok(Recovery::Reconcile);
            }
            ensure!(new_deadline > now, "Expired replacement lease");
            s.attempt = s.attempt.checked_add(1).context("Attempt exhausted")?;
            s.deadline = new_deadline;
            save_state(tx, &s)?;
            Ok(Recovery::Resume(s.attempt))
        })
    }

    /// Append an already schema-validated backend event and update its projection in the same transaction.
    pub fn apply_build_event(
        &self,
        id: &Identity,
        source: EventSource,
        event: &Value,
        now: u64,
    ) -> Result<BuildState> {
        self.tx(|tx| {
            let mut s = read_state(tx, id)?;
            ensure!(
                event["protocol"] == "flywheel.build.v1"
                    && event["identity"] == serde_json::to_value(id)?,
                "Build event identity mismatch"
            );
            let seq = event["seq"]
                .as_u64()
                .filter(|n| *n > 0)
                .context("Invalid sequence")?;
            if seq <= s.last_seq {
                let raw: String = tx.query_row(
                    "SELECT payload FROM build_events WHERE operation=? AND seq=?",
                    params![id.operation_id, seq],
                    |r| r.get(0),
                )?;
                ensure!(
                    serde_json::from_str::<Value>(&raw)? == *event,
                    "Conflicting replay"
                );
                return Ok(s);
            }
            ensure!(seq == s.last_seq + 1, "Sequence gap after {}", s.last_seq);
            let attempt = event["attempt"]
                .as_u64()
                .filter(|n| *n > 0)
                .context("Invalid attempt")?;
            let kind = field(event, "kind")?;
            match source {
                EventSource::NativeWorker => s.check_worker(attempt, now)?,
                EventSource::DelegatedJournal => {
                    ensure!(
                        s.authority == Authority::Delegated
                            && seq <= s.observed_seq
                            && attempt >= s.attempt
                            && attempt <= s.observed_attempt,
                        "Unobserved or stale delegated event"
                    );
                    s.attempt = attempt;
                }
                EventSource::Reconciler => ensure!(
                    s.authority == Authority::Native
                        && attempt == s.attempt
                        && matches!(kind, "effect_receipt" | "usage" | "outcome" | "cancel_ack"),
                    "Invalid reconciliation event"
                ),
            }
            ensure!(
                !s.terminal() || (kind == "usage" && source != EventSource::NativeWorker),
                "Execution finished"
            );
            s.apply(kind, event)?;
            s.last_seq = seq;
            if source == EventSource::DelegatedJournal && seq == s.observed_seq {
                s.attempt = s.observed_attempt;
            }
            tx.execute(
                "INSERT INTO build_events(operation,seq,payload) VALUES(?,?,?)",
                params![id.operation_id, seq, serde_json::to_string(event)?],
            )?;
            save_state(tx, &s)?;
            Ok(s)
        })
    }
}

impl BuildState {
    fn check_worker(&self, attempt: u64, now: u64) -> Result<()> {
        ensure!(
            self.authority == Authority::Native && self.attempt == attempt && now < self.deadline,
            "Expired or stale worker attempt"
        );
        Ok(())
    }

    fn apply(&mut self, kind: &str, event: &Value) -> Result<()> {
        match kind {
            "progress" => {
                let head: Option<String> =
                    serde_json::from_value(event.get("head_sha").context("Missing head")?.clone())?;
                if self.head_sha != head {
                    ensure!(self.intent.is_none(), "Reconcile existing destination");
                    self.head_sha = head;
                    self.proofs.clear();
                }
            }
            "validation" => {
                let proof = &event["proof"];
                ensure!(
                    self.head_sha.as_deref() == Some(field(proof, "head_sha")?)
                        && proof["base_sha"] == self.inputs["base_sha"]
                        && proof["contract_digest"] == self.inputs["contract_digest"],
                    "Proof revision mismatch"
                );
                let criterion = serde_json::json!({
                    "profile": proof["profile"],
                    "assertion": proof["assertion"],
                    "test_inputs_digest": proof["test_inputs_digest"]
                });
                ensure!(
                    self.inputs["criteria"]
                        .as_array()
                        .is_some_and(|cs| cs.contains(&criterion)),
                    "Unknown criterion"
                );
                let key = canonical_digest(&criterion)?;
                if proof["verdict"] == "verified" {
                    ensure!(
                        proof["base_result"] == "expected_assertion"
                            && proof["base_exit"].as_u64().is_some_and(|v| v > 0)
                            && proof["head_exit"] == 0
                            && proof["head_sha"] != proof["base_sha"],
                        "Unverified regression"
                    );
                    self.proofs.insert(key, proof.clone());
                } else {
                    self.proofs.remove(&key);
                }
            }
            "cancel_ack" => {
                ensure!(self.cancellation.is_some(), "No cancellation requested");
                let disposition = field(event, "disposition")?;
                ensure!(
                    self.intent.is_none() || disposition == "reconcile_delivery",
                    "Reconcile delivery"
                );
                self.cancel_ack = Some(disposition.into());
            }
            "publish_intent" => {
                let dest = &event["destination"];
                ensure!(
                    self.intent.is_none() && self.cancellation.is_none() && self.has_proof()?,
                    "Build cannot publish"
                );
                ensure!(
                    self.head_sha.as_deref() == Some(field(dest, "head_sha")?)
                        && dest["base_ref"] == self.inputs["base_ref"]
                        && dest["base_sha"] == self.inputs["base_sha"]
                        && dest["repository"] == self.identity.repository
                        && field(dest, "head_ref")? != field(dest, "base_ref")?,
                    "Destination mismatch"
                );
                self.intent = Some(dest.clone());
            }
            "effect_receipt" => {
                ensure!(
                    self.intent.as_ref() == event.get("destination") && self.intent.is_some(),
                    "Receipt destination mismatch"
                );
                let effect = field(event, "effect")?;
                let confirmed = event["status"] == "confirmed";
                ensure!(
                    matches!(effect, "branch_push" | "draft_pr")
                        && matches!(
                            field(event, "status")?,
                            "confirmed" | "conflict" | "unresolved"
                        ),
                    "Unknown receipt"
                );
                ensure!(
                    event["draft_pr_number"].as_u64().is_some_and(|n| n > 0)
                        == (confirmed && effect == "draft_pr")
                        && event["operator_action"].is_null() == confirmed,
                    "Receipt evidence mismatch"
                );
                if effect == "draft_pr" {
                    ensure!(self.confirmed("branch_push"), "Branch receipt required");
                }
                self.receipts.insert(effect.into(), event.clone());
            }
            "usage" => {
                let report = field(event, "report_id")?;
                let total: u32 = serde_json::from_value(event["total_cents"].clone())?;
                let final_usage = event["final"]
                    .as_bool()
                    .context("Missing final usage flag")?;
                if let Some(old) = self.reports.get(report) {
                    ensure!(*old == (total, final_usage), "Conflicting usage report");
                } else {
                    ensure!(
                        !self.final_usage
                            && total >= self.reported_cents
                            && total <= self.budget_cents,
                        "Invalid cumulative usage"
                    );
                    self.reported_cents = total;
                    self.final_usage = final_usage;
                    self.reports.insert(report.into(), (total, final_usage));
                    self.non_replayable |= total > 0;
                }
            }
            "outcome" => {
                let status = field(event, "status")?;
                ensure!(
                    event["head_sha"] == serde_json::to_value(&self.head_sha)?,
                    "Outcome head mismatch"
                );
                match status {
                    "awaiting_reconciliation" => {
                        ensure!(self.intent.is_some(), "No publish intent")
                    }
                    "verified_draft_pr" => ensure!(
                        self.confirmed("branch_push")
                            && self.confirmed("draft_pr")
                            && self.has_proof()?,
                        "Missing draft evidence"
                    ),
                    "cancelled" => ensure!(
                        self.cancel_ack.as_deref() == Some("stopping") && self.intent.is_none(),
                        "Unresolved cancellation"
                    ),
                    "failed" => ensure!(self.intent.is_none(), "Unresolved publish intent"),
                    "no_change" => ensure!(
                        self.intent.is_none()
                            && (self.head_sha.is_none()
                                || event["head_sha"] == self.inputs["base_sha"]),
                        "Changed build"
                    ),
                    _ => bail!("Unknown build outcome"),
                }
                self.outcome = Some(status.into());
            }
            _ => bail!("Unsupported build event"),
        }
        Ok(())
    }

    fn confirmed(&self, effect: &str) -> bool {
        self.receipts
            .get(effect)
            .is_some_and(|r| r["status"] == "confirmed")
    }

    fn has_proof(&self) -> Result<bool> {
        let criteria = self.inputs["criteria"]
            .as_array()
            .ok_or_else(|| anyhow!("Missing criteria"))?;
        for criterion in criteria {
            if !self.proofs.contains_key(&canonical_digest(criterion)?) {
                return Ok(false);
            }
        }
        Ok(!criteria.is_empty())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::Role;
    use serde_json::json;
    use std::{
        fs,
        path::{Path, PathBuf},
        process::Command,
        sync::Barrier,
        thread,
    };
    use uuid::Uuid;

    struct Database(PathBuf);
    impl Database {
        fn new() -> Result<Self> {
            let path = std::env::temp_dir().join(format!("flywheel-build-{}", Uuid::new_v4()));
            fs::create_dir(&path)?;
            Ok(Self(path))
        }
        fn path(&self) -> PathBuf {
            self.0.join("hub.db")
        }
    }
    impl Drop for Database {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn exchange() -> Vec<Value> {
        serde_json::from_str(include_str!(
            "../../../contracts/build-v1/examples/retry-exchange.json"
        ))
        .unwrap()
    }

    fn owner() -> User {
        User {
            id: "owner-ada".into(),
            role: Role::Editor,
            budget_cents: 75,
            max_active_steps: 4,
            token: String::new(),
            read_owners: vec![],
            worker_token: None,
            central_token: None,
            cloud_token: None,
        }
    }

    fn insert_run(store: &Store, name: &str) -> Result<Run> {
        let mut w = store.templates()?.remove(0).workflow;
        w.budget_cents = 150;
        let Step::Agent { ceiling_cents, .. } = &mut w.steps[0] else {
            panic!("agent fixture")
        };
        *ceiling_cents = 75;
        let mut r = Run::new(
            w,
            owner().id,
            "reviewer-lee".into(),
            "central".into(),
            "calendar".into(),
            0,
        )?;
        r.id = name.into();
        store.insert(&r)?;
        Ok(r)
    }

    #[test]
    fn competing_databases_share_one_reservation_with_text_workers() -> Result<()> {
        let tmp = Database::new()?;
        let left = Store::open(&tmp.path())?;
        let right = Store::open(&tmp.path())?;
        let submit = exchange().remove(0);
        let mut other = submit.clone();
        other["inputs"]["source_id"] = json!("jira/CAL-8");
        other["inputs"]["run_id"] = json!("run-18");
        other["identity"]["operation_id"] = json!("op-18");
        other["identity"]["input_digest"] = json!(canonical_digest(&other["inputs"])?);
        insert_run(&left, "run-17")?;
        insert_run(&right, "run-18")?;
        let barrier = Barrier::new(2);
        let compete = |store: &Store, req: &Value| {
            barrier.wait();
            store.admit_build(&owner(), Authority::Native, req, 10)
        };
        let (a, b) = thread::scope(|s| {
            let a = s.spawn(|| compete(&left, &submit));
            let b = s.spawn(|| compete(&right, &other));
            (a.join().unwrap(), b.join().unwrap())
        });
        let (winner, loser, winning_req) = match (a, b) {
            (Ok(a), Err(b)) => (a, b, &submit),
            (Err(a), Ok(b)) => (b, a, &other),
            result => panic!("expected exactly one admission: {result:?}"),
        };
        assert!(loser.to_string().contains("allowance"));
        assert!(winner.created);
        let retry = left.admit_build(&owner(), Authority::Native, winning_req, 999)?;
        assert!(!retry.created);
        assert_eq!(retry.state.deadline, 10);
        assert_eq!(retry.state.committed_cents(), 75);
        assert_eq!(
            left.tx(|tx| Ok(
                tx.query_row("SELECT count(*) FROM build_assignments", [], |r| r
                    .get::<_, i64>(0))?
            ))?,
            1
        );
        assert!(right
            .claim("central", &owner(), None, 1, |_| true)?
            .is_none());
        let mut forged = winning_req.clone();
        forged["inputs"]["budget_cents"] = json!(1);
        assert!(right
            .admit_build(&owner(), Authority::Native, &forged, 11)
            .is_err());
        let mut wrong_owner = winner.state.identity.clone();
        wrong_owner.principal = "member-bo".into();
        assert!(right.build_state(&wrong_owner).is_err());
        Ok(())
    }

    #[test]
    fn replay_after_process_exit_preserves_intent_and_settles_once() -> Result<()> {
        const PATH_VAR: &str = "FLYWHEEL_TEST_CRASH_DB";
        let trace = exchange();
        if let Some(db) = std::env::var_os(PATH_VAR) {
            let store = Store::open(Path::new(&db))?;
            insert_run(&store, "run-17")?;
            let id = store
                .admit_build(&owner(), Authority::Native, &trace[0], 10)?
                .state
                .identity;
            for event in &trace[4..7] {
                store.apply_build_event(&id, EventSource::NativeWorker, event, 1)?;
            }
            std::process::exit(23);
        }
        let tmp = Database::new()?;
        let exit = Command::new(std::env::current_exe()?)
            .args([
                "--exact",
                "store::builds::tests::replay_after_process_exit_preserves_intent_and_settles_once",
            ])
            .env(PATH_VAR, tmp.path())
            .output()?;
        assert_eq!(
            exit.status.code(),
            Some(23),
            "{}",
            String::from_utf8_lossy(&exit.stdout)
        );
        let store = Store::open(&tmp.path())?;
        let s = store
            .lookup_build("owner-ada", "jira/CAL-7", "7", "fix")?
            .unwrap();
        assert_eq!(s.last_seq, 3);
        assert!(s.intent.is_some());
        let id = s.identity;
        assert_eq!(store.recover_build(&id, 10, 20)?, Recovery::Reconcile);
        assert_eq!(
            store
                .apply_build_event(&id, EventSource::NativeWorker, &trace[6], 15)?
                .last_seq,
            3
        );
        assert!(store
            .apply_build_event(&id, EventSource::NativeWorker, &trace[7], 15)
            .is_err());
        let mut conflict = trace[6].clone();
        conflict["destination"]["head_ref"] = json!("refs/heads/other");
        assert!(store
            .apply_build_event(&id, EventSource::Reconciler, &conflict, 15)
            .is_err());
        assert!(store
            .apply_build_event(&id, EventSource::Reconciler, &trace[8], 15)
            .is_err());
        for event in trace.iter().skip(7).filter(|e| e.get("seq").is_some()) {
            let state = store.apply_build_event(&id, EventSource::Reconciler, event, 15)?;
            if state.last_seq == 6 {
                assert_eq!(state.committed_cents(), 75);
                assert!(!state.terminal());
            }
        }
        let final_state =
            store.apply_build_event(&id, EventSource::Reconciler, &trace[trace.len() - 2], 16)?;
        assert_eq!(
            (final_state.last_seq, final_state.committed_cents()),
            (9, 24)
        );
        assert_eq!(final_state.receipts["draft_pr"]["draft_pr_number"], 12);
        assert_eq!(store.build_events(&id, 3, 100)?.len(), 6);
        assert_eq!(store.recover_build(&id, 20, 30)?, Recovery::Finished);
        Ok(())
    }

    #[test]
    fn native_expiry_renews_only_safe_work_and_retains_unknown_spend() -> Result<()> {
        let store = Store::open(Path::new(":memory:"))?;
        insert_run(&store, "run-17")?;
        let trace = exchange();
        let id = store
            .admit_build(&owner(), Authority::Native, &trace[0], 10)?
            .state
            .identity;
        store.renew_build(&id, 1, 9, 12)?;
        assert_eq!(store.recover_build(&id, 10, 20)?, Recovery::Wait);
        assert!(store.renew_build(&id, 1, 12, 20).is_err());
        assert_eq!(store.recover_build(&id, 12, 20)?, Recovery::Resume(2));
        assert_eq!(store.recover_build(&id, 12, 20)?, Recovery::Wait);
        assert!(store
            .apply_build_event(&id, EventSource::NativeWorker, &trace[4], 13)
            .is_err());
        store.fence_build_effect(&id, 2, 13)?;
        assert_eq!(store.recover_build(&id, 20, 30)?, Recovery::Reconcile);
        store.cancel_build(&id, "stop")?;
        let mut event = json!({"protocol":"flywheel.build.v1","identity":id,"kind":"cancel_ack",
            "attempt":2,"seq":1,"disposition":"stopping"});
        store.apply_build_event(&id, EventSource::Reconciler, &event, 21)?;
        event = json!({"protocol":"flywheel.build.v1","identity":id,"kind":"outcome",
            "attempt":2,"seq":2,"status":"cancelled","head_sha":null,"reason":"cancelled"});
        let closed = store.apply_build_event(&id, EventSource::Reconciler, &event, 22)?;
        assert_eq!(closed.committed_cents(), 75);
        assert_eq!(store.recover_build(&id, 25, 30)?, Recovery::Reconcile);
        let mut usage = trace[trace.len() - 2].clone();
        usage["seq"] = json!(3);
        usage["attempt"] = json!(2);
        let settled = store.apply_build_event(&id, EventSource::Reconciler, &usage, 30)?;
        assert_eq!(settled.committed_cents(), 24);
        assert_eq!(store.recover_build(&id, 31, 40)?, Recovery::Finished);
        Ok(())
    }

    #[test]
    fn cumulative_reports_preserve_the_reservation_until_final_settlement() -> Result<()> {
        let store = Store::open(Path::new(":memory:"))?;
        insert_run(&store, "run-17")?;
        let mut other = insert_run(&store, "other")?;
        let trace = exchange();
        let id = store
            .admit_build(&owner(), Authority::Native, &trace[0], 100)?
            .state
            .identity;
        let mut report = json!({
            "protocol":"flywheel.build.v1", "kind":"usage", "identity":id, "seq":1,
            "attempt":1, "report_id":"partial", "total_cents":12, "final":false
        });
        let partial = store.apply_build_event(&id, EventSource::NativeWorker, &report, 10)?;
        assert_eq!(
            (partial.reported_cents, partial.committed_cents()),
            (12, 75)
        );
        report["seq"] = json!(2);
        report["total_cents"] = json!(20);
        assert!(store
            .apply_build_event(&id, EventSource::NativeWorker, &report, 11)
            .is_err());
        assert_eq!(store.build_state(&id)?.last_seq, 1);
        report["total_cents"] = json!(12);
        let repeated = store.apply_build_event(&id, EventSource::NativeWorker, &report, 12)?;
        assert_eq!(
            (repeated.reported_cents, repeated.committed_cents()),
            (12, 75)
        );
        report["seq"] = json!(3);
        report["total_cents"] = json!(24);
        report["final"] = json!(true);
        report["report_id"] = json!("final");
        store.apply_build_event(&id, EventSource::NativeWorker, &report, 13)?;
        let Step::Agent { ceiling_cents, .. } = &mut other.workflow.steps[0] else {
            panic!("agent fixture")
        };
        *ceiling_cents = 51;
        store.insert(&other)?;
        assert!(store
            .claim("central", &owner(), Some(&other.id), 14, |_| true)?
            .is_some());
        assert_eq!(store.tx(|tx| available_budget(tx, &owner(), &other))?, 0);
        Ok(())
    }

    #[test]
    fn delegated_timeout_only_polls_and_replays_across_fences() -> Result<()> {
        let store = Store::open(Path::new(":memory:"))?;
        insert_run(&store, "run-17")?;
        let trace = exchange();
        let id = store
            .admit_build(&owner(), Authority::Delegated, &trace[0], 10)?
            .state
            .identity;
        for now in [10, 20] {
            assert_eq!(
                store.recover_build(&id, now, now + 10)?,
                Recovery::Poll { after_seq: 0 }
            );
        }
        assert!(store.renew_build(&id, 1, 1, 20).is_err());
        store.observe_build(&id, 2, 2, 30)?;
        assert_eq!(store.build_state(&id)?.last_seq, 0);
        store.apply_build_event(&id, EventSource::DelegatedJournal, &trace[4], 22)?;
        let advanced =
            store.apply_build_event(&id, EventSource::DelegatedJournal, &trace[5], 22)?;
        assert_eq!((advanced.last_seq, advanced.attempt), (2, 2));
        store.observe_build(&id, 2, 3, 31)?;
        assert!(store
            .apply_build_event(&id, EventSource::DelegatedJournal, &trace[6], 22)
            .is_err());
        assert!(store.observe_build(&id, 1, 3, 40).is_err());
        assert_eq!(
            store.recover_build(&id, 31, 41)?,
            Recovery::Poll { after_seq: 2 }
        );
        Ok(())
    }

    #[test]
    fn migration_preserves_legacy_snapshots_and_existing_budget() -> Result<()> {
        let tmp = Database::new()?;
        let store = Store::open(&tmp.path())?;
        let mut run = insert_run(&store, "legacy")?;
        run.spent_cents = 1;
        store.insert(&run)?;
        let mut raw = serde_json::to_value(&run)?;
        raw.as_object_mut().unwrap().remove("template_id");
        drop(store);
        let db = Connection::open(tmp.path())?;
        db.execute_batch("DROP TABLE build_events; DROP TABLE build_assignments;")?;
        db.execute(
            "UPDATE runs SET snapshot=? WHERE id='legacy'",
            [serde_json::to_string(&raw)?],
        )?;
        drop(db);
        let upgraded = Store::open(&tmp.path())?;
        assert_eq!(
            serde_json::to_value(upgraded.get("legacy")?)?["spent_cents"],
            1
        );
        insert_run(&upgraded, "run-17")?;
        assert!(upgraded
            .admit_build(&owner(), Authority::Native, &exchange()[0], 10)
            .unwrap_err()
            .to_string()
            .contains("allowance"));
        let stored: String = upgraded.tx(|tx| {
            Ok(
                tx.query_row("SELECT snapshot FROM runs WHERE id='legacy'", [], |r| {
                    r.get(0)
                })?,
            )
        })?;
        assert_eq!(serde_json::from_str::<Value>(&stored)?, raw);
        Ok(())
    }
}
