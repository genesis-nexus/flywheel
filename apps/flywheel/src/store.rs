use anyhow::{anyhow, Result};
use flywheel_engine::{Decision, Job, Receipt, Run, Workflow};
use rusqlite::{params, Connection, OptionalExtension, Transaction};
use serde::Serialize;
use std::{path::Path, sync::Mutex};

#[derive(serde::Deserialize)]
pub struct Review {
    pub attempt: u8,
    pub cursor: usize,
    pub decision: Decision,
    pub note: String,
}

pub struct Store(Mutex<Connection>);
#[derive(Serialize)]
pub struct Template {
    pub id: String,
    pub workflow: Workflow,
}
fn decode(raw: String) -> Result<Run> {
    Ok(serde_json::from_str(&raw)?)
}
fn write(tx: &Transaction<'_>, run: &Run) -> Result<()> {
    let reserved = run.lease.as_ref().map(|l| l.reserved_cents).unwrap_or(0);
    tx.execute("INSERT INTO runs(id,owner,reviewer,target,status,created,committed,snapshot) VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET status=excluded.status,committed=excluded.committed,snapshot=excluded.snapshot",
        params![run.id,run.owner,run.reviewer,run.target,serde_json::to_value(run.status)?.as_str(),run.created_at,run.spent_cents+reserved,serde_json::to_string(run)?])?;
    Ok(())
}
fn load(tx: &Transaction<'_>, id: &str) -> Result<Run> {
    let s = tx
        .query_row("SELECT snapshot FROM runs WHERE id=?", [id], |r| r.get(0))
        .optional()?
        .ok_or_else(|| anyhow!("Run unavailable"))?;
    decode(s)
}
impl Store {
    pub fn open(path: &Path) -> Result<Self> {
        let mut db = Connection::open(path)?;
        db.execute_batch(include_str!("../../../db/schema.sql"))?;
        crate::outcomes::migrate(&mut db)?;
        for (id, src) in [
            ("delivery", include_str!("../../../templates/delivery.json")),
            ("research", include_str!("../../../templates/research.json")),
            ("browser", include_str!("../../../templates/browser.json")),
            (
                "hermes-coding",
                include_str!("../../../templates/hermes-coding.json"),
            ),
            (
                "hermes-pr-review",
                include_str!("../../../templates/hermes-pr-review.json"),
            ),
            (
                "assisted",
                include_str!("../../../templates/assisted-review.json"),
            ),
        ] {
            let w: Workflow = serde_json::from_str(src)?;
            w.validate()?;
            db.execute(
                "INSERT OR IGNORE INTO templates(id,definition) VALUES(?,?)",
                params![id, src],
            )?;
        }
        Ok(Self(Mutex::new(db)))
    }
    pub(crate) fn tx<T>(&self, f: impl FnOnce(&Transaction<'_>) -> Result<T>) -> Result<T> {
        let mut db = self
            .0
            .lock()
            .map_err(|_| anyhow!("Database lock unavailable"))?;
        let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
        let value = f(&tx)?;
        tx.commit()?;
        Ok(value)
    }
    pub fn templates(&self) -> Result<Vec<Template>> {
        self.tx(|tx| {
            let mut stmt = tx.prepare("SELECT id,definition FROM templates ORDER BY rowid")?;
            let pairs =
                stmt.query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))?;
            let mut rows = vec![];
            for p in pairs {
                let (id, s) = p?;
                rows.push(Template {
                    id,
                    workflow: serde_json::from_str(&s)?,
                });
            }
            Ok(rows)
        })
    }
    pub fn import(&self, id: &str, w: &Workflow) -> Result<()> {
        w.validate()?;
        self.tx(|tx| {
            for step in &w.steps {
                crate::resources::instructions(tx, step)?;
            }
            tx.execute(
                "INSERT INTO templates(id,definition) VALUES(?,?)",
                params![id, serde_json::to_string(w)?],
            )?;
            Ok(())
        })
    }
    pub fn insert(&self, r: &Run) -> Result<()> {
        self.tx(|tx| write(tx, r))
    }
    pub fn get(&self, id: &str) -> Result<Run> {
        self.tx(|tx| load(tx, id))
    }
    pub fn list(&self, user: &str, admin: bool, read_owners: &[String]) -> Result<Vec<Run>> {
        let query = "WITH recent AS (
            SELECT id FROM runs WHERE ?1 OR owner=?2 OR reviewer=?2
                OR owner IN (SELECT value FROM json_each(?3))
            ORDER BY created DESC, rowid DESC LIMIT 100)
            SELECT snapshot FROM runs WHERE id IN recent
                OR (status='review' AND reviewer=?2)
            ORDER BY created DESC, rowid DESC";
        self.tx(|tx| {
            let mut stmt = tx.prepare(query)?;
            let rows = stmt.query_map(
                params![admin, user, serde_json::to_string(read_owners)?],
                |row| row.get(0),
            )?;
            rows.map(|row| decode(row?)).collect()
        })
    }
    pub fn outcomes(
        &self,
        user: &str,
        admin: bool,
        owners: &[String],
        filter: &crate::outcomes::Filter,
    ) -> Result<serde_json::Value> {
        self.tx(|tx| crate::outcomes::query(tx, user, admin, owners, filter))
    }
    pub fn stop_coding(&self, id: &str, now: u64, actor: &str, attempt: u8) -> Result<Run> {
        self.tx(|tx| {
            let mut run = load(tx, id)?;
            run.stop_coding(now, actor, attempt)?;
            write(tx, &run)?;
            Ok(run)
        })
    }
    pub fn decide(&self, id: &str, now: u64, actor: &str, review: Review) -> Result<Run> {
        self.tx(|tx| {
            let mut r = load(tx, id)?;
            r.decide(
                now,
                actor,
                review.attempt,
                review.cursor,
                review.decision,
                review.note,
            )?;
            if r.template_id.as_deref() == Some("hermes-coding")
                && r.status == flywheel_engine::Status::Completed
                && matches!(review.decision, Decision::Approve)
            {
                let (ordinal, evidence) = r
                    .artifacts
                    .iter()
                    .enumerate()
                    .next_back()
                    .ok_or_else(|| anyhow!("No candidate"))?;
                tx.execute(
                    "INSERT INTO coding_signoffs(run,attempt,ordinal,reviewer,evidence_id) VALUES(?,?,?,?,?)",
                    params![
                        r.id,
                        r.attempt,
                        ordinal,
                        actor,
                        evidence.artifact.verification_id
                    ],
                )?;
            }
            write(tx, &r)?;
            Ok(r)
        })
    }
    pub fn claim(
        &self,
        target: &str,
        run_id: Option<&str>,
        now: u64,
        budget: impl Fn(&str) -> u64,
        available: impl Fn(&str) -> bool,
    ) -> Result<Option<Job>> {
        let query = "SELECT snapshot FROM runs WHERE target=?1 AND status='queued'
                     AND (?2 IS NULL OR id=?2) ORDER BY created,rowid";
        self.tx(|tx| {
            let mut stmt = tx.prepare(query)?;
            let queued = stmt.query_map(params![target, run_id], |row| row.get(0))?;
            for entry in queued {
                let mut run = decode(entry?)?;
                let Some(flywheel_engine::Step::Agent { adapter, .. }) =
                    run.workflow.steps.get(run.cursor)
                else {
                    continue;
                };
                if !available(adapter) {
                    continue;
                }
                let used: u64 = tx.query_row(
                    "SELECT COALESCE(SUM(committed),0) FROM runs WHERE owner=?",
                    [&run.owner],
                    |row| row.get(0),
                )?;
                let available_cents = budget(&run.owner).saturating_sub(used);
                let mut next = run.claim(now, available_cents);
                if let Some(job) = &mut next {
                    job.instruction =
                        crate::resources::instructions(tx, &run.workflow.steps[run.cursor])?;
                }
                write(tx, &run)?;
                if next.is_some() {
                    return Ok(next);
                }
            }
            Ok(None)
        })
    }
    pub fn renew(&self, id: &str, target: &str, now: u64, lease: &str) -> Result<()> {
        self.tx(|tx| {
            let mut r = load(tx, id)?;
            anyhow::ensure!(r.target == target, "Runner target mismatch");
            r.renew(now, lease)?;
            write(tx, &r)
        })
    }
    pub fn finish(
        &self,
        id: &str,
        target: &str,
        now: u64,
        lease: &str,
        out: Result<Receipt, String>,
    ) -> Result<()> {
        self.tx(|tx| {
            let mut r = load(tx, id)?;
            anyhow::ensure!(r.target == target, "Runner target mismatch");
            let previous = r.artifacts.len();
            r.complete(now, lease, out)?;
            crate::outcomes::index(tx, &r, previous)?;
            write(tx, &r)
        })
    }
    pub fn demand(&self, target: &str) -> Result<Vec<serde_json::Value>> {
        let query = "SELECT snapshot FROM runs WHERE target=? AND status='queued' ORDER BY created,rowid LIMIT 50";
        self.tx(|tx| {
            let mut stmt = tx.prepare(query)?;
            let rows = stmt.query_map([target], |row| row.get(0))?;
            rows.map(|row| {
                let run = decode(row?)?;
                Ok(serde_json::json!({"id":run.id, "attempt":run.attempt, "cursor":run.cursor}))
            })
            .collect()
        })
    }
    pub fn expire(&self, now: u64) -> Result<()> {
        self.tx(|tx| {
            let mut stmt = tx.prepare("SELECT snapshot FROM runs WHERE status='running'")?;
            let rows = stmt.query_map([], |r| r.get(0))?;
            for row in rows {
                let mut r = decode(row?)?;
                if r.lease.as_ref().is_some_and(|l| l.expires_at <= now) {
                    r.fail_lease(
                        now,
                        "Lease expired; reservation retained for reconciliation",
                    );
                    write(tx, &r)?;
                }
            }
            Ok(())
        })
    }
}
