use crate::store::Store;
use anyhow::{ensure, Result};
use flywheel_engine::Step;
use rusqlite::{params, OptionalExtension, Transaction};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Change {
    pub parent: Option<String>,
    kind: String,
    name: String,
    body: String,
    #[serde(default)]
    archived: bool,
}

impl Change {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            matches!(self.kind.as_str(), "prompt" | "skill"),
            "Invalid resource type"
        );
        ensure!(
            !self.name.trim().is_empty() && self.name.len() <= 120,
            "Use a name up to 120 bytes"
        );
        ensure!(
            !self.body.trim().is_empty() && self.body.len() <= 4000,
            "Use 1–4000 bytes of instruction text"
        );
        ensure!(
            !self.archived || self.parent.is_some(),
            "Only existing resources can be archived"
        );
        Ok(())
    }
}

#[derive(Serialize)]
pub struct Revision {
    revision: String,
    resource_id: String,
    version: u32,
    kind: String,
    name: String,
    body: String,
    archived: bool,
    author: String,
}

pub fn list(store: &Store) -> Result<Vec<Revision>> {
    store.tx(|tx| {
        let mut stmt = tx.prepare(
            "SELECT revision,resource_id,version,kind,name,body,archived,author
             FROM resources ORDER BY resource_id,version DESC",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(Revision {
                revision: r.get(0)?,
                resource_id: r.get(1)?,
                version: r.get(2)?,
                kind: r.get(3)?,
                name: r.get(4)?,
                body: r.get(5)?,
                archived: r.get(6)?,
                author: r.get(7)?,
            })
        })?;
        Ok(rows.collect::<rusqlite::Result<Vec<_>>>()?)
    })
}

pub fn save(store: &Store, change: Change, author: &str) -> Result<String> {
    store.tx(|tx| {
        let revision = Uuid::new_v4().to_string();
        let (id, version) = if let Some(parent) = &change.parent {
            let sql = "SELECT resource_id, version+1 FROM resources AS p WHERE revision=? AND kind=?
                 AND NOT EXISTS(SELECT 1 FROM resources n WHERE n.resource_id=p.resource_id AND n.version>p.version)";
            tx.query_row(sql, params![parent, change.kind], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, u32>(1)?))
            })
            .optional()?
            .ok_or_else(|| anyhow::anyhow!("This resource changed. Reopen its latest version."))?
        } else {
            (Uuid::new_v4().to_string(), 1)
        };
        tx.execute(
            "INSERT INTO resources(revision,resource_id,version,kind,name,body,archived,author)
             VALUES(?,?,?,?,?,?,?,?)",
            params![
                revision,
                id,
                version,
                change.kind,
                change.name.trim(),
                change.body,
                change.archived,
                author
            ],
        )?;
        Ok(revision)
    })
}

pub fn instructions(tx: &Transaction<'_>, step: &Step) -> Result<String> {
    let Step::Agent {
        prompt,
        skills,
        instruction,
        ..
    } = step
    else {
        return Ok(String::new());
    };
    let mut sections = Vec::new();
    let mut read = |revision: &str, kind: &str| -> Result<()> {
        let sql = "SELECT name,body FROM resources WHERE revision=? AND kind=?";
        let (name, body): (String, String) = tx
            .query_row(sql, params![revision, kind], |r| Ok((r.get(0)?, r.get(1)?)))
            .optional()?
            .ok_or_else(|| anyhow::anyhow!("Unknown {kind} revision"))?;
        sections.push(format!("{name}\n{body}"));
        Ok(())
    };
    if let Some(revision) = prompt {
        read(revision, "prompt")?;
    }
    for revision in skills {
        read(revision, "skill")?;
    }
    if !instruction.is_empty() {
        sections.push(instruction.clone());
    }
    Ok(sections.join("\n\n"))
}
