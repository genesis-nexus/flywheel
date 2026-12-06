//! Deterministic workflow transitions. All timestamps are supplied by the caller.
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Workflow {
    #[serde(default)]
    pub memory: bool,
    pub name: String,
    pub description: String,
    pub steps: Vec<Step>,
    pub rework_from: usize,
    pub max_attempts: u8,
    pub budget_cents: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum Step {
    Agent {
        name: String,
        adapter: String,
        instruction: String,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        when_changed: Vec<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        prompt: Option<String>,
        #[serde(default, skip_serializing_if = "Vec::is_empty")]
        skills: Vec<String>,
        ceiling_cents: u32,
    },
    Evaluate {
        name: String,
        min_chars: usize,
        terms: Vec<String>,
    },
    Approval {
        name: String,
        nudge_after_seconds: u64,
    },
}

impl Step {
    pub fn name(&self) -> &str {
        match self {
            Self::Agent { name, .. }
            | Self::Evaluate { name, .. }
            | Self::Approval { name, .. } => name,
        }
    }
}
impl Workflow {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            !self.name.trim().is_empty() && self.name.len() <= 120,
            "Supply a name up to 120 bytes"
        );
        ensure!(
            self.description.len() <= 2000 && (1..=32).contains(&self.steps.len()),
            "Use 1–32 steps and a short description"
        );
        ensure!((1..=10).contains(&self.max_attempts), "Use 1–10 attempts");
        ensure!(self.budget_cents <= 1_000_000, "Run ceiling exceeds limit");
        ensure!(
            matches!(self.steps.get(self.rework_from), Some(Step::Agent { .. })),
            "Rework must start at an agent step"
        );
        let mut seen_agent = false;
        for (index, step) in self.steps.iter().enumerate() {
            ensure!(
                !step.name().trim().is_empty() && step.name().len() <= 100,
                "Each step needs a short name"
            );
            match step {
                Step::Agent {
                    adapter,
                    instruction,
                    prompt,
                    skills,
                    when_changed,
                    ..
                } => {
                    if !when_changed.is_empty() {
                        ensure!(adapter == "browser" && index == self.rework_from + 1
                            && matches!(&self.steps[self.rework_from], Step::Agent { adapter, .. } if adapter == "git-changes")
                            && matches!(self.steps.get(index + 1), Some(Step::Approval { .. })),
                            "Place a conditional browser check between the Git rework step and an approval");
                        ensure!(
                            when_changed.len() <= 32
                                && when_changed
                                    .iter()
                                    .all(|p| valid_path(p.strip_suffix('/').unwrap_or(p))),
                            "Use repository-relative paths or directory prefixes ending in /"
                        );
                    }
                    ensure!(
                        !adapter.trim().is_empty()
                            && adapter.len() <= 80
                            && (!instruction.trim().is_empty() || prompt.is_some())
                            && skills.len() <= 8
                            && skills
                                .iter()
                                .collect::<std::collections::BTreeSet<_>>()
                                .len()
                                == skills.len()
                            && instruction.len() <= 8000,
                        "Invalid agent configuration"
                    );
                    seen_agent = true;
                }
                Step::Evaluate {
                    min_chars, terms, ..
                } => {
                    ensure!(
                        seen_agent && index > self.rework_from,
                        "Place checks after the rework step"
                    );
                    ensure!(
                        *min_chars <= 32000
                            && terms.len() <= 24
                            && terms.iter().all(|t| !t.trim().is_empty() && t.len() <= 150),
                        "Invalid evaluation rubric"
                    );
                }
                Step::Approval {
                    nudge_after_seconds,
                    ..
                } => {
                    ensure!(
                        seen_agent
                            && index > self.rework_from
                            && (1..=604800).contains(nudge_after_seconds),
                        "Place a timed approval after the rework step"
                    );
                }
            }
        }
        Ok(())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Status {
    Queued,
    Running,
    Review,
    Completed,
    Failed,
    BudgetBlocked,
    Rejected,
    Cancelled,
}
fn valid_path(path: &str) -> bool {
    !path.is_empty()
        && path.len() <= 1024
        && !path.chars().any(char::is_control)
        && path.split('/').all(|part| !matches!(part, "" | "." | ".."))
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ChangeSet {
    pub base: String,
    pub head: String,
    /// An absent list means the worker could not enumerate the whole change.
    pub paths: Option<Vec<String>>,
}
impl ChangeSet {
    fn valid(&self) -> bool {
        let oid = |s: &str| {
            matches!(s.len(), 40 | 64)
                && s.bytes()
                    .all(|c| c.is_ascii_digit() || matches!(c, b'a'..=b'f'))
        };
        oid(&self.base)
            && oid(&self.head)
            && self.paths.as_ref().is_none_or(|paths| {
                paths.len() <= 256
                    && paths.iter().map(String::len).sum::<usize>() <= 8192
                    && paths.iter().all(|p| valid_path(p))
            })
    }
    fn route(&self, rules: &[String]) -> PathMatch {
        match &self.paths {
            None => PathMatch::Incomplete,
            Some(paths)
                if paths.iter().any(|p| {
                    rules
                        .iter()
                        .any(|r| p == r || (r.ends_with('/') && p.starts_with(r)))
                }) =>
            {
                PathMatch::Matched
            }
            Some(_) => PathMatch::Skipped,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PathMatch {
    Matched,
    Incomplete,
    Skipped,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CheckRoute {
    pub attempt: u8,
    pub step: usize,
    pub source_attempt: u8,
    pub revision: String,
    pub reason: PathMatch,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Artifact {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub change_set: Option<ChangeSet>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tested_revision: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verification_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tests_passed: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub repository: Option<String>,
    pub label: String,
    pub body: String,
    pub url: Option<String>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Evidence {
    pub attempt: u8,
    pub step: usize,
    pub artifact: Artifact,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Grade {
    pub attempt: u8,
    pub step: usize,
    pub passed: usize,
    pub total: usize,
    pub misses: Vec<String>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Event {
    pub at: u64,
    pub actor: String,
    pub message: String,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Lease {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub renew_until: Option<u64>,
    pub id: String,
    pub expires_at: u64,
    pub reserved_cents: u32,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RevisionRequest {
    pub attempt: u8,
    pub cursor: usize,
    pub note: String,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Run {
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub check_routes: Vec<CheckRoute>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub revision_request: Option<RevisionRequest>,
    #[serde(default)]
    pub template_id: Option<String>,
    pub id: String,
    pub workflow: Workflow,
    pub owner: String,
    pub reviewer: String,
    pub target: String,
    pub brief: String,
    pub created_at: u64,
    pub status: Status,
    pub cursor: usize,
    pub attempt: u8,
    pub spent_cents: u32,
    pub lease: Option<Lease>,
    pub review_due: Option<u64>,
    pub feedback: String,
    pub artifacts: Vec<Evidence>,
    pub grades: Vec<Grade>,
    pub events: Vec<Event>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MemoryHint {
    pub id: i64,
    pub text: String,
    pub source_run: String,
    pub observations: u32,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Job {
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub memory: Vec<MemoryHint>,
    pub run_id: String,
    pub lease_id: String,
    pub adapter: String,
    pub instruction: String,
    pub brief: String,
    pub attempt: u8,
    pub feedback: String,
    pub previous: Option<Artifact>,
    pub ceiling_cents: u32,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Receipt {
    pub artifact: Artifact,
    pub cost_cents: u32,
}
#[derive(Debug, Clone, Copy, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Decision {
    Approve,
    RetryCheck,
    Revise,
    Reject,
}

impl Run {
    pub fn new(
        workflow: Workflow,
        owner: String,
        reviewer: String,
        target: String,
        brief: String,
        now: u64,
    ) -> Result<Self> {
        workflow.validate()?;
        ensure!(
            !brief.trim().is_empty() && brief.len() <= 8000,
            "Supply a brief of 1–8000 bytes"
        );
        let mut run = Self {
            check_routes: Vec::new(),
            revision_request: None,
            template_id: None,
            id: Uuid::new_v4().to_string(),
            workflow,
            owner: owner.clone(),
            reviewer,
            target,
            brief,
            created_at: now,
            status: Status::Queued,
            cursor: 0,
            attempt: 1,
            spent_cents: 0,
            lease: None,
            review_due: None,
            feedback: String::new(),
            artifacts: vec![],
            grades: vec![],
            events: vec![],
        };
        run.event(now, &owner, "Started run");
        Ok(run)
    }
    fn event(&mut self, now: u64, actor: &str, message: &str) {
        self.events.push(Event {
            at: now,
            actor: actor.into(),
            message: message.into(),
        });
    }
    fn revise(&mut self, now: u64, feedback: String) {
        self.feedback = feedback;
        self.review_due = None;
        if self.attempt >= self.workflow.max_attempts {
            self.status = Status::Failed;
            self.event(now, "engine", "Attempt limit reached");
        } else {
            self.attempt += 1;
            self.cursor = self.workflow.rework_from;
            self.status = Status::Queued;
        }
    }
    pub fn advance(&mut self, now: u64) {
        while self.status == Status::Queued {
            let Some(step) = self.workflow.steps.get(self.cursor) else {
                self.status = Status::Completed;
                self.event(now, "engine", "Completed workflow");
                break;
            };
            match step {
                Step::Agent { when_changed, .. } if !when_changed.is_empty() => {
                    if self
                        .check_routes
                        .last()
                        .is_some_and(|r| r.attempt == self.attempt && r.step == self.cursor)
                    {
                        break;
                    }
                    let Some(changes) = self
                        .artifacts
                        .last()
                        .filter(|e| e.attempt == self.attempt && e.step + 1 == self.cursor)
                        .and_then(|e| e.artifact.change_set.as_ref())
                    else {
                        self.status = Status::Failed;
                        self.event(now, "engine", "Missing pinned Git change receipt");
                        break;
                    };
                    let reason = changes.route(when_changed);
                    self.check_routes.push(CheckRoute {
                        attempt: self.attempt,
                        step: self.cursor,
                        source_attempt: self.attempt,
                        revision: changes.head.clone(),
                        reason,
                    });
                    if reason != PathMatch::Skipped {
                        break;
                    }
                    self.event(
                        now,
                        "engine",
                        "Skipped browser check: no watched path changed",
                    );
                    self.cursor += 1;
                }
                Step::Agent { .. } => break,
                Step::Approval {
                    nudge_after_seconds,
                    ..
                } => {
                    self.status = Status::Review;
                    self.review_due = Some(now + nudge_after_seconds);
                    self.event(now, "engine", "Requested owner review");
                }
                Step::Evaluate {
                    min_chars, terms, ..
                } => {
                    let body = self
                        .artifacts
                        .last()
                        .map(|a| a.artifact.body.as_str())
                        .unwrap_or("");
                    let mut misses = Vec::new();
                    if body.chars().count() < *min_chars {
                        misses.push(format!("Need at least {min_chars} characters"));
                    }
                    let lower = body.to_lowercase();
                    for term in terms {
                        if !lower.contains(&term.to_lowercase()) {
                            misses.push(format!("Missing term: {term}"));
                        }
                    }
                    let total = terms.len() + 1;
                    self.grades.push(Grade {
                        attempt: self.attempt,
                        step: self.cursor,
                        passed: total - misses.len(),
                        total,
                        misses: misses.clone(),
                    });
                    self.event(
                        now,
                        "evaluator",
                        &format!("Rubric: {} of {total} checks passed", total - misses.len()),
                    );
                    if misses.is_empty() {
                        self.cursor += 1;
                    } else {
                        self.revise(now, misses.join(". "));
                    }
                }
            }
        }
    }
    pub fn claim(&mut self, now: u64, available_cents: u64) -> Option<Job> {
        if self.status != Status::Queued {
            return None;
        }
        let Step::Agent {
            adapter,
            instruction,
            ceiling_cents,
            ..
        } = self.workflow.steps.get(self.cursor)?
        else {
            return None;
        };
        if u64::from(*ceiling_cents) > available_cents
            || *ceiling_cents > self.workflow.budget_cents.saturating_sub(self.spent_cents)
        {
            self.status = Status::BudgetBlocked;
            self.event(now, "engine", "Reservation exceeds run or user budget");
            return None;
        }
        let lease_id = Uuid::new_v4().to_string();
        let job = Job {
            memory: Vec::new(),
            run_id: self.id.clone(),
            lease_id: lease_id.clone(),
            adapter: adapter.clone(),
            instruction: instruction.clone(),
            brief: self.brief.clone(),
            attempt: self.attempt,
            feedback: self.feedback.clone(),
            previous: if let Some(route) = self
                .check_routes
                .last()
                .filter(|r| r.step == self.cursor && r.attempt == self.attempt)
            {
                self.artifacts
                    .iter()
                    .rev()
                    .find(|e| e.attempt == route.source_attempt && e.step + 1 == route.step)
            } else {
                self.artifacts.last()
            }
            .map(|v| v.artifact.clone()),
            ceiling_cents: *ceiling_cents,
        };
        self.lease = Some(Lease {
            renew_until: Some(now + 1200),
            id: lease_id,
            expires_at: now + 120,
            reserved_cents: *ceiling_cents,
        });
        self.status = Status::Running;
        self.event(now, "runner", "Claimed agent step");
        Some(job)
    }
    pub fn renew(&mut self, now: u64, lease_id: &str) -> Result<()> {
        let lease = self.lease.as_mut().context("No active lease")?;
        ensure!(
            self.status == Status::Running && lease.id == lease_id && now < lease.expires_at,
            "Stale worker heartbeat"
        );
        let limit = lease.renew_until.context("Lease is not renewable")?;
        ensure!(now < limit, "Step time limit reached");
        lease.expires_at = (now + 120).min(limit);
        Ok(())
    }
    pub fn fail_lease(&mut self, now: u64, reason: &str) {
        if let Some(lease) = self.lease.take() {
            self.spent_cents += lease.reserved_cents;
            self.status = Status::Failed;
            self.event(now, "runner", reason);
        }
    }
    pub fn complete(
        &mut self,
        now: u64,
        lease_id: &str,
        result: Result<Receipt, String>,
    ) -> Result<()> {
        let Some(lease) = self.lease.as_ref() else {
            bail!("Lease is no longer active")
        };
        ensure!(
            self.status == Status::Running && lease.id == lease_id && lease.expires_at > now,
            "Stale worker receipt"
        );
        match result {
            Ok(out) => {
                ensure!(
                    out.cost_cents <= lease.reserved_cents,
                    "Receipt exceeds reservation"
                );
                ensure!(
                    !out.artifact.body.trim().is_empty()
                        && out.artifact.body.len() <= 32000
                        && out.artifact.label.len() <= 200,
                    "Invalid artifact size"
                );
                let is_source = matches!(&self.workflow.steps[self.cursor], Step::Agent { adapter, .. } if adapter == "git-changes");
                ensure!(
                    match &out.artifact.change_set {
                        Some(changes) => is_source && changes.valid(),
                        None => !is_source,
                    },
                    "Invalid Git change receipt"
                );
                if let Some(route) = self
                    .check_routes
                    .last()
                    .filter(|r| r.attempt == self.attempt && r.step == self.cursor)
                {
                    ensure!(
                        out.artifact.tested_revision.as_deref() == Some(route.revision.as_str()),
                        "Browser receipt does not match the pinned revision"
                    );
                }
                self.spent_cents += out.cost_cents;
                self.lease = None;
                let checks_failed = out.artifact.tests_passed == Some(false);
                self.artifacts.push(Evidence {
                    attempt: self.attempt,
                    step: self.cursor,
                    artifact: out.artifact,
                });
                self.event(now, "runner", "Recorded step outcome");
                if checks_failed {
                    self.status = Status::Failed;
                    self.event(now, "verifier", "Candidate failed independent verification");
                    return Ok(());
                }
                self.cursor += 1;
                self.status = Status::Queued;
                self.advance(now);
            }
            Err(reason) => self.fail_lease(now, &reason),
        }
        Ok(())
    }
    pub fn stop_coding(&mut self, now: u64, actor: &str, attempt: u8) -> Result<()> {
        ensure!(
            self.template_id.as_deref() == Some("hermes-coding") && self.owner == actor,
            "Only the owner can stop this coding run"
        );
        ensure!(self.attempt == attempt, "Run attempt changed");
        if self.status == Status::Cancelled {
            return Ok(());
        }
        ensure!(
            matches!(
                self.status,
                Status::Queued | Status::Running | Status::Review
            ),
            "Run already ended"
        );
        if let Some(lease) = self.lease.take() {
            self.spent_cents += lease.reserved_cents;
        }
        self.status = Status::Cancelled;
        self.review_due = None;
        self.event(now, actor, "Stopped coding run");
        Ok(())
    }
    pub fn decide(
        &mut self,
        now: u64,
        actor: &str,
        attempt: u8,
        cursor: usize,
        decision: Decision,
        note: String,
    ) -> Result<()> {
        ensure!(
            self.status == Status::Review && self.attempt == attempt && self.cursor == cursor,
            "Approval has changed; refresh the run"
        );
        ensure!(
            actor == self.reviewer,
            "Only the assigned reviewer can decide"
        );
        let retry = if matches!(decision, Decision::RetryCheck) {
            Some(
                self.check_routes
                    .last()
                    .filter(|r| {
                        r.attempt == attempt
                            && r.reason != PathMatch::Skipped
                            && r.step + 1 == cursor
                    })
                    .context("No completed conditional browser check to retry")?
                    .clone(),
            )
        } else {
            None
        };
        ensure!(
            note.len() <= 2000
                && (!matches!(decision, Decision::Revise | Decision::RetryCheck)
                    || !note.trim().is_empty()),
            "Supply a revision note of up to 2000 bytes"
        );
        self.review_due = None;
        self.event(now, actor, &format!("{decision:?} — {note}"));
        match decision {
            Decision::Approve => {
                self.cursor += 1;
                self.status = Status::Queued;
                self.advance(now);
            }
            Decision::Reject => self.status = Status::Rejected,
            Decision::Revise | Decision::RetryCheck => {
                self.revision_request = Some(RevisionRequest {
                    attempt,
                    cursor,
                    note: note.clone(),
                });
                self.revise(now, note);
                if let Some(route) = retry.filter(|_| self.status == Status::Queued) {
                    self.cursor = route.step;
                    self.check_routes.push(CheckRoute {
                        attempt: self.attempt,
                        ..route
                    });
                    self.event(
                        now,
                        "engine",
                        "Retrying browser check at the same Git revision",
                    );
                }
            }
        }
        Ok(())
    }
}
