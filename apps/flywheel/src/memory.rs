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
            Decision::Revise => "review_correction",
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
