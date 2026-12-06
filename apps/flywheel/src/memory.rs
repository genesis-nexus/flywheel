use crate::store::Store;
use anyhow::{ensure, Context, Result};
use flywheel_engine::{Decision, Job, MemoryHint, Run, Status, Step};
use rusqlite::{params, Transaction};
use serde_json::{json, Value};
use std::{env, time::Duration};

fn producing_step(run: &Run, gate: usize) -> Option<usize> {
    run.workflow.steps[..gate]
        .iter()
        .rposition(|step| matches!(step, Step::Agent { .. }))
}

struct Note<'a> {
    gate: usize,
    attempt: u8,
    kind: &'a str,
    text: &'a str,
}

fn stage(tx: &Transaction<'_>, run: &Run, note: Note<'_>, now: u64) -> Result<()> {
    // PostgreSQL text cannot represent a NUL. The original stays in the run history.
    if note.text.contains('\0') {
        return Ok(());
    }
    let Some(template) = &run.template_id else {
        return Ok(());
    };
    let Some(step) = producing_step(run, note.gate) else {
        return Ok(());
    };
    tx.execute(
        "INSERT INTO workflow_memory_outbox(run_id,owner,workflow,step,attempt,gate,kind,note,occurred)
         VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id,attempt,gate,kind) DO NOTHING",
        params![run.id, run.owner, template, step, note.attempt, note.gate, note.kind, note.text, now],
    )?;
    Ok(())
}

pub fn review(
    tx: &Transaction<'_>,
    run: &Run,
    decision: Decision,
    note: &str,
    now: u64,
) -> Result<()> {
    if run.workflow.memory && !note.trim().is_empty() {
        let kind = match decision {
            Decision::Revise | Decision::RetryCheck => "review_correction",
            Decision::Approve => "approval_note",
            Decision::Reject => return Ok(()),
        };
        stage(
            tx,
            run,
            Note {
                gate: run.cursor,
                attempt: run.attempt,
                kind,
                text: note,
            },
            now,
        )?;
    }
    Ok(())
}

pub fn transition(tx: &Transaction<'_>, run: &Run, now: u64) -> Result<()> {
    if !run.workflow.memory {
        return Ok(());
    }
    if matches!(
        run.status,
        Status::Rejected | Status::Failed | Status::BudgetBlocked
    ) {
        tx.execute(
            "DELETE FROM workflow_memory_outbox WHERE run_id=?",
            [&run.id],
        )?;
    }
    if run.status == Status::Completed {
        for grade in run.grades.iter().filter(|g| !g.misses.is_empty()) {
            if run
                .grades
                .iter()
                .any(|g| g.step == grade.step && g.attempt > grade.attempt && g.misses.is_empty())
            {
                let note = format!(
                    "An earlier attempt needed these rubric checks before it passed: {}",
                    grade.misses.join("; ")
                );
                stage(
                    tx,
                    run,
                    Note {
                        gate: grade.step,
                        attempt: grade.attempt,
                        kind: "verified_rubric",
                        text: &note,
                    },
                    now,
                )?;
            }
        }
    }
    Ok(())
}

#[derive(Clone)]
pub struct Broker {
    client: reqwest::Client,
    url: String,
    token: String,
}
impl Broker {
    pub fn configured() -> Result<Option<Self>> {
        let Ok(url) = env::var("FLYWHEEL_MEMORY_URL") else {
            return Ok(None);
        };
        let origin = flywheel_adapters::endpoint(&url)?;
        ensure!(origin.path() == "/", "Use a memory service origin");
        let token =
            env::var("FLYWHEEL_MEMORY_TOKEN").context("Set the hub-to-memory credential")?;
        ensure!(token.len() >= 24, "Use a dedicated memory credential");
        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(4))
            .redirect(reqwest::redirect::Policy::none())
            .build()?;
        Ok(Some(Self {
            client,
            url: url.trim_end_matches('/').into(),
            token,
        }))
    }
    pub async fn call(&self, action: &str, body: Value) -> Result<Value> {
        let mut res = self
            .client
            .post(format!("{}/{}", self.url, action))
            .bearer_auth(&self.token)
            .json(&body)
            .send()
            .await?
            .error_for_status()?;
        let mut bytes = Vec::new();
        while let Some(part) = res.chunk().await? {
            ensure!(
                bytes.len() + part.len() <= 128_000,
                "Memory response exceeds limit"
            );
            bytes.extend_from_slice(&part);
        }
        Ok(serde_json::from_slice(&bytes)?)
    }
    pub async fn enrich(&self, job: &mut Job, store: &Store) -> Result<()> {
        let run = store.get(&job.run_id)?;
        if !run.workflow.memory || run.template_id.is_none() {
            return Ok(());
        }
        let answer = self
            .call("recall", json!({"run":job.run_id,"lease":job.lease_id}))
            .await?;
        let hints: Vec<MemoryHint> = serde_json::from_value(answer)?;
        ensure!(
            hints.len() <= 5 && hints.iter().map(|h| h.text.len()).sum::<usize>() <= 2400,
            "Memory context exceeds budget"
        );
        if !hints.is_empty() {
            let ids: Vec<_> = hints.iter().map(|h| format!("#{}", h.id)).collect();
            store.record_recall(job, &ids, crate::server::now())?;
        }
        job.memory = hints;
        Ok(())
    }
}

/// Stage the human's note and the evidence they reviewed. Delivery also checks
/// completion and the publisher's final observation under the orchestration lock.
pub(crate) fn build_review(
    tx: &Transaction<'_>,
    id: &str,
    head: &str,
    note: &str,
    now: u64,
) -> Result<()> {
    if note.trim().is_empty() {
        return Ok(());
    }
    ensure!(
        note.len() <= 2000 && !note.contains('\0'),
        "Invalid reviewer note"
    );
    let run = crate::store::load(tx, id)?;
    if !run.workflow.memory {
        return Ok(());
    }
    let raw: String = tx.query_row(
        "SELECT state FROM build_assignments WHERE operation=? AND owner=?",
        params![id, run.owner],
        |r| r.get(0),
    )?;
    let state: Value = serde_json::from_str(&raw)?;
    let proofs = state["proofs"].as_object().context("Missing validation")?;
    let criteria = state["inputs"]["criteria"]
        .as_array()
        .context("Missing criteria")?;
    ensure!(
        state["outcome"] == "verified_draft_pr"
            && state["head_sha"] == head
            && !criteria.is_empty()
            && state["receipts"]["branch_push"]["status"] == "confirmed"
            && state["receipts"]["draft_pr"]["status"] == "confirmed",
        "Confirmed delivery required"
    );
    for criterion in criteria {
        let proof = proofs
            .get(&crate::store::builds::canonical_digest(criterion)?)
            .context("Missing regression proof")?;
        ensure!(
            proof["head_sha"] == head
                && proof["base_sha"] == state["inputs"]["base_sha"]
                && proof["verdict"] == "verified"
                && proof["contract_digest"] == state["inputs"]["contract_digest"]
                && proof["base_result"] == "expected_assertion"
                && proof["head_exit"] == 0,
            "Current regression proof required"
        );
    }
    let evidence = json!({"repository":state["identity"]["repository"],"draft_pr":state["receipts"]["draft_pr"]["draft_pr_number"],
                        "head_sha":head,"base_sha":state["inputs"]["base_sha"],"source_revision":state["inputs"]["source_revision"],
                        "contract_digest":state["inputs"]["contract_digest"],"reviewer":run.reviewer,"proofs":proofs});
    tx.execute(
        "INSERT INTO build_memory_evidence VALUES(?,?,?)",
        params![id, head, evidence.to_string()],
    )?;
    stage(
        tx,
        &run,
        Note {
            gate: run.cursor,
            attempt: run.attempt,
            kind: "verified_build_review",
            text: note,
        },
        now,
    )
}
