use crate::config::User;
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
fn available_slots(tx: &Transaction<'_>, user: &User) -> Result<u32> {
    let active: u32 = tx.query_row(
        "SELECT COUNT(*) FROM runs WHERE owner=? AND status='running'",
        [&user.id],
        |row| row.get(0),
    )?;
    Ok(user.max_active_steps.saturating_sub(active))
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
    pub fn history(&self, owner: &str, before: Option<i64>) -> Result<serde_json::Value> {
        self.tx(|tx| {
            let mut stmt = tx.prepare(
                "SELECT rowid,snapshot FROM runs WHERE owner=?1 AND rowid<?2
                 ORDER BY rowid DESC LIMIT 51",
            )?;
            let mut rows = stmt.query(params![owner, before.unwrap_or(i64::MAX)])?;
            let mut runs = Vec::new();
            let mut last = None;
            let mut next = None;
            while let Some(row) = rows.next()? {
                if runs.len() == 50 {
                    next = last;
                    break;
                }
                last = Some(row.get::<_, i64>(0)?);
                runs.push(decode(row.get(1)?)?);
            }
            Ok(serde_json::json!({"runs": runs, "before": next}))
        })
    }
    pub fn approvals(&self, reviewer: &str) -> Result<Vec<serde_json::Value>> {
        self.tx(|tx| {
            let mut stmt = tx.prepare(
                "SELECT snapshot FROM runs WHERE reviewer=? AND status='review' ORDER BY rowid",
            )?;
            let rows = stmt.query_map([reviewer], |row| row.get(0))?;
            rows.map(|row| {
                let r = decode(row?)?;
                Ok(serde_json::json!({
                    "id":r.id, "workflow":{"name":r.workflow.name}, "brief":r.brief,
                    "attempt":r.attempt, "cursor":r.cursor, "review_due":r.review_due,
                    "evidence":r.artifacts.iter().filter(|v| v.attempt == r.attempt).collect::<Vec<_>>(),
                    "grade":r.grades.last().filter(|g| g.attempt == r.attempt)
                }))
            }).collect()
        })
    }
    pub fn outcomes(
        &self,
        user: &str,
        filter: &crate::outcomes::Filter,
    ) -> Result<serde_json::Value> {
        self.tx(|tx| crate::outcomes::query(tx, user, filter))
    }
    pub fn decide(&self, id: &str, now: u64, actor: &str, review: Review) -> Result<Run> {
        self.tx(|tx| {
            let mut r = load(tx, id)?;
            crate::memory::review(tx, &r, review.decision, &review.note, now)?;
            r.decide(
                now,
                actor,
                review.attempt,
                review.cursor,
                review.decision,
                review.note,
            )?;
            crate::memory::transition(tx, &r, now)?;
            write(tx, &r)?;
            Ok(r)
        })
    }
    pub fn claim(
        &self,
        target: &str,
        user: &User,
        run_id: Option<&str>,
        now: u64,
        available: impl Fn(&str) -> bool,
    ) -> Result<Option<Job>> {
        let query = "SELECT snapshot FROM runs WHERE target=?1 AND status='queued'
                     AND owner=?3 AND (?2 IS NULL OR id=?2) ORDER BY created,rowid";
        self.tx(|tx| {
            if available_slots(tx, user)? == 0 {
                return Ok(None);
            }
            let mut stmt = tx.prepare(query)?;
            let queued = stmt.query_map(params![target, run_id, user.id], |row| row.get(0))?;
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
                let available_cents = u64::from(user.budget_cents).saturating_sub(used);
                let mut next = run.claim(now, available_cents);
                if let Some(job) = &mut next {
                    job.instruction =
                        crate::resources::instructions(tx, &run.workflow.steps[run.cursor])?;
                }
                if run.status == flywheel_engine::Status::BudgetBlocked {
                    crate::memory::transition(tx, &run, now)?;
                }
                write(tx, &run)?;
                if next.is_some() {
                    return Ok(next);
                }
            }
            Ok(None)
        })
    }
    pub fn record_recall(&self, job: &Job, ids: &[String], now: u64) -> Result<()> {
        self.tx(|tx| {
            let mut run = load(tx, &job.run_id)?;
            let lease = run.lease.as_ref().ok_or_else(|| anyhow!("Missing lease"))?;
            let active = lease.id == job.lease_id && lease.expires_at > now;
            anyhow::ensure!(active, "Inactive memory lease");
            run.events.push(flywheel_engine::Event {
                at: now,
                actor: "memory".into(),
                message: format!("Recalled workflow lessons {}", ids.join(", ")),
            });
            write(tx, &run)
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
            crate::memory::transition(tx, &r, now)?;
            write(tx, &r)
        })
    }
    pub fn demand(&self, target: &str, user: &User) -> Result<Vec<serde_json::Value>> {
        let query = "SELECT snapshot FROM runs WHERE target=? AND owner=? AND status='queued' ORDER BY created,rowid LIMIT ?";
        self.tx(|tx| {
            let mut stmt = tx.prepare(query)?;
            let limit = available_slots(tx, user)?.min(50);
            let rows = stmt.query_map(params![target, user.id, limit], |row| row.get(0))?;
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
                    crate::memory::transition(tx, &r, now)?;
                    write(tx, &r)?;
                }
            }
            Ok(())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn history_pages_stay_with_the_owner_when_new_runs_arrive() -> Result<()> {
        let store = Store::open(Path::new(":memory:"))?;
        let template = store.templates()?.remove(0).workflow;
        let mut run = Run::new(
            template,
            "a".into(),
            "reviewer".into(),
            "central".into(),
            "History paging".into(),
            1,
        )?;
        for i in 0..53 {
            run.id = i.to_string();
            run.owner = if i == 1 { "b" } else { "a" }.into();
            store.insert(&run)?;
        }
        let page = store.history("a", None)?;
        assert_eq!(page["runs"].as_array().unwrap().len(), 50);
        run.id = "new".into();
        store.insert(&run)?;
        let rest = store.history("a", page["before"].as_i64())?;
        assert_eq!(rest["runs"][0]["id"], "2");
        assert_eq!(rest["runs"][1]["id"], "0");
        assert!(rest["before"].is_null());
        assert_eq!(store.history("b", None)?["runs"][0]["id"], "1");
        Ok(())
    }
}
