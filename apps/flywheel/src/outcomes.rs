//! A transactional projection of run evidence across the complete history.
use anyhow::{ensure, Result};
use flywheel_adapters::{artifact_repository, valid_repository};
use flywheel_engine::Run;
use rusqlite::{params, Connection, Transaction};
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Default, Deserialize)]
pub struct Filter {
    pub repo: Option<String>,
    pub kind: Option<String>,
    pub pr: Option<u32>,
    #[serde(default)]
    pub offset: u32,
}

impl Filter {
    pub fn validate(&self) -> Result<()> {
        if let Some(repo) = &self.repo {
            ensure!(
                repo == "~" || valid_repository(repo),
                "Use owner/repository or ~ for unassigned outcomes"
            );
        }
        ensure!(
            matches!(self.kind.as_deref(), None | Some("all") | Some("pr")),
            "Unknown outcome kind"
        );
        ensure!(
            self.pr.is_none()
                || (self.pr != Some(0) && self.repo.as_deref().is_some_and(|r| r != "~")),
            "A PR number requires a repository"
        );
        Ok(())
    }
}

pub fn index(tx: &Transaction<'_>, run: &Run, from: usize) -> Result<()> {
    let mut times = run
        .events
        .iter()
        .filter(|e| e.actor == "runner" && e.message == "Recorded step outcome")
        .skip(from);
    for (ordinal, evidence) in run.artifacts.iter().enumerate().skip(from) {
        let a = &evidence.artifact;
        let (repo, pr) = artifact_repository(a);
        let at = times.next().map_or(run.created_at, |e| e.at);
        let step = run
            .workflow
            .steps
            .get(evidence.step)
            .map(|s| s.name())
            .unwrap_or("Step");
        tx.execute(
            "INSERT INTO outcomes(run_id, ordinal, repository, pr_number, label, url,
             workflow, step, attempt, produced_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            params![
                run.id,
                ordinal,
                repo.unwrap_or_default(),
                pr,
                a.label,
                a.url,
                run.workflow.name,
                step,
                evidence.attempt,
                at
            ],
        )?;
    }
    Ok(())
}

pub fn migrate(db: &mut Connection) -> Result<()> {
    let tx = db.transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)?;
    let version: i32 = tx.query_row("PRAGMA user_version", [], |row| row.get(0))?;
    if version == 0 {
        {
            let mut stmt = tx.prepare("SELECT snapshot FROM runs ORDER BY created, rowid")?;
            let snapshots = stmt.query_map([], |row| row.get::<_, String>(0))?;
            for row in snapshots {
                index(&tx, &serde_json::from_str(&row?)?, 0)?;
            }
        }
        tx.pragma_update(None, "user_version", 1)?;
    }
    tx.commit()?;
    Ok(())
}

const VISIBLE: &str = " FROM outcomes o JOIN runs r ON r.id=o.run_id
 WHERE (?1 OR r.owner=?2 OR r.reviewer=?2 OR r.owner IN (SELECT value FROM json_each(?3)))";
const FILTER: &str = " AND (?4 IS NULL OR o.repository=?4) AND (?5=0 OR o.pr_number IS NOT NULL)
 AND (?6 IS NULL OR o.pr_number=?6)";
const PAGE_SIZE: u32 = 30;

pub fn query(
    tx: &Transaction<'_>,
    user: &str,
    admin: bool,
    owners: &[String],
    f: &Filter,
) -> Result<Value> {
    let grants = serde_json::to_string(owners)?;
    let groups = format!(
        "SELECT o.repository, COUNT(*), COUNT(o.pr_number){VISIBLE}
         GROUP BY o.repository ORDER BY o.repository"
    );
    let mut stmt = tx.prepare(&groups)?;
    let repositories = stmt
        .query_map(params![admin, user, grants], |r| {
            Ok(json!({
                "repository": r.get::<_, String>(0)?,
                "outcomes": r.get::<_, u64>(1)?,
                "pull_requests": r.get::<_, u64>(2)?
            }))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let repo = f.repo.as_deref().map(|r| {
        if r == "~" {
            String::new()
        } else {
            r.to_ascii_lowercase()
        }
    });
    let prs = f.kind.as_deref() == Some("pr");
    let total: u64 = tx.query_row(
        &format!("SELECT COUNT(*){VISIBLE}{FILTER}"),
        params![admin, user, grants, repo, prs, f.pr],
        |r| r.get(0),
    )?;
    let rows = format!(
        "SELECT o.run_id, o.ordinal, o.repository, o.pr_number, o.label, o.url,
         o.workflow, o.step, o.attempt, o.produced_at{VISIBLE}{FILTER}
         ORDER BY o.produced_at DESC, o.id DESC LIMIT ?7 OFFSET ?8"
    );
    let mut stmt = tx.prepare(&rows)?;
    let items = stmt
        .query_map(
            params![admin, user, grants, repo, prs, f.pr, PAGE_SIZE, f.offset],
            |r| {
                Ok(json!({
                    "run_id": r.get::<_, String>(0)?, "ordinal": r.get::<_, usize>(1)?,
                    "repository": r.get::<_, String>(2)?, "pr": r.get::<_, Option<u32>>(3)?,
                    "label": r.get::<_, String>(4)?, "url": r.get::<_, Option<String>>(5)?,
                    "workflow": r.get::<_, String>(6)?, "step": r.get::<_, String>(7)?,
                    "attempt": r.get::<_, u8>(8)?, "produced_at": r.get::<_, u64>(9)?
                }))
            },
        )?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({
        "items": items, "repositories": repositories, "total": total,
        "offset": f.offset, "page_size": PAGE_SIZE
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use flywheel_engine::{Artifact, Evidence, Workflow};

    #[test]
    fn legacy_data_is_backfilled_once_and_repo_counts_respect_visibility() -> Result<()> {
        let mut db = Connection::open_in_memory()?;
        db.execute_batch(include_str!("../../../db/schema.sql"))?;
        let workflow: Workflow =
            serde_json::from_str(include_str!("../../../templates/delivery.json"))?;
        let mut run = Run::new(
            workflow,
            "owner".into(),
            "reviewer".into(),
            "central".into(),
            "Review scope".into(),
            1,
        )?;
        run.artifacts.push(Evidence {
            step: 0,
            attempt: 1,
            artifact: Artifact {
                verification_id: None,
                tests_passed: None,
                repository: None,
                label: "PR".into(),
                body: "Evidence".into(),
                url: Some("https://github.com/Example/Widgets/pull/7/files?x=1".into()),
            },
        });
        for n in 0..105 {
            if n == 1 {
                run.artifacts.clear();
            }
            run.id = format!("run-{n}");
            db.execute(
                "INSERT INTO runs(id,owner,reviewer,target,status,created,committed,snapshot)
                 VALUES(?,?,?,?,?,?,0,?)",
                params![
                    run.id,
                    run.owner,
                    run.reviewer,
                    "central",
                    "review",
                    n,
                    serde_json::to_string(&run)?
                ],
            )?;
        }
        migrate(&mut db)?;
        migrate(&mut db)?;
        let tx = db.transaction()?;
        let filter = Filter {
            repo: Some("EXAMPLE/widgets".into()),
            pr: Some(7),
            ..Default::default()
        };
        let shared = query(&tx, "viewer", false, &["owner".into()], &filter)?;
        assert_eq!(shared["items"][0]["pr"], 7);
        assert_eq!(shared["items"][0]["run_id"], "run-0");
        assert_eq!(shared["total"], 1);
        let hidden = query(&tx, "other", false, &[], &filter)?;
        assert_eq!(hidden["total"], 0);
        assert_eq!(hidden["repositories"], json!([]));
        Ok(())
    }
}
