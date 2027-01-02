//! Deterministic workflow transitions. All timestamps are supplied by the caller.
use anyhow::{bail, ensure, Context, Result};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

const WORKER_LOST: &str = "Worker lost before returning a result; queued one more attempt";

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
                    ..
                } => {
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
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Artifact {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub verification_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tests_passed: Option<bool>,
    /// A patch-only run never ran the project tests; this records that its check passed.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub patch_verified: Option<bool>,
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
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AgentPhase {
    PreparingExample,
    PreparingModelInput,
    RequestingModel,
    ContactingAgent,
    CheckingOutput,
}

impl AgentPhase {
    fn description(self) -> &'static str {
        match self {
            Self::PreparingExample => "Preparing the example output",
            Self::PreparingModelInput => "Preparing the model input",
            Self::RequestingModel => "Requesting a model response",
            Self::ContactingAgent => "Sending the task to the agent",
            Self::CheckingOutput => "Checking the returned output",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Event {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub step: Option<usize>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub attempt: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub phase: Option<AgentPhase>,
    pub at: u64,
    pub actor: String,
    pub message: String,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Lease {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub renew_until: Option<u64>,
    // The trusted coding worker uses claim time to pin its profile's deadline once.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub claimed_at: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent_seconds: Option<u64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub account: Option<String>,
    pub id: String,
    pub expires_at: u64,
    pub reserved_cents: u32,
}
impl Lease {
    fn expiry_reason(&self) -> Option<String> {
        let seconds = self.agent_seconds?;
        let limit = if self.renew_until.is_some_and(|end| end <= self.expires_at) {
            format!("agent_seconds={seconds}")
        } else {
            "120-second lease heartbeat".into()
        };
        let account = self.account.as_deref().unwrap_or("unpooled");
        Some(format!(
            "Coding run lease expired (account: {account}, limit: {limit})"
        ))
    }
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Run {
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
    pub fn event(&mut self, now: u64, actor: &str, message: &str) {
        self.push_event(now, actor, message, None);
    }
    fn push_event(&mut self, now: u64, actor: &str, message: &str, phase: Option<AgentPhase>) {
        self.events.push(Event {
            step: self.workflow.steps.get(self.cursor).map(|_| self.cursor),
            attempt: Some(self.attempt),
            phase,
            at: now,
            actor: actor.into(),
            message: message.into(),
        });
    }
    pub fn agent_progress(&mut self, now: u64, lease_id: &str, phase: AgentPhase) -> Result<()> {
        let lease = self.lease.as_ref().context("No active lease")?;
        ensure!(
            self.status == Status::Running && lease.id == lease_id && now < lease.expires_at,
            "Stale worker progress"
        );
        if !self
            .events
            .iter()
            .rev()
            .take_while(|e| e.step == Some(self.cursor) && e.attempt == Some(self.attempt))
            .any(|e| e.phase == Some(phase))
        {
            self.push_event(now, "runner", phase.description(), Some(phase));
        }
        Ok(())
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
            self.event(now, "engine", "Queued another attempt");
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
            previous: self.artifacts.last().map(|v| v.artifact.clone()),
            ceiling_cents: *ceiling_cents,
        };
        self.lease = Some(Lease {
            // The evolve shim caps experiments at 12h. Allow the HTTP adapter's 13h
            // ceiling, still requiring heartbeats every 120s. Coding pins its own
            // deadline in the store. All other agents keep the legacy ceiling.
            renew_until: Some(now + if adapter == "evolve" { 46_800 } else { 1200 }),
            claimed_at: (adapter == "hermes-coding").then_some(now),
            agent_seconds: None,
            account: None,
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
            let expiry = if now >= lease.expires_at {
                lease.expiry_reason()
            } else {
                None
            };
            self.event(now, "runner", expiry.as_deref().unwrap_or(reason));
        }
    }
    /// The worker stopped renewing its lease, so nobody knows how far the step got.
    /// The two built-in Hermes steps only return an artifact, so one of them can run again.
    pub fn lose_worker(&mut self, now: u64) {
        let replay = self
            .lease
            .as_ref()
            .is_some_and(|lease| lease.renew_until.is_none_or(|end| lease.expires_at < end))
            && matches!(
                self.workflow.steps.get(self.cursor),
                Some(Step::Agent { adapter, .. }) if matches!(adapter.as_str(), "hermes-coding" | "hermes-pr-review")
            )
            && !self.events.iter().any(|e| e.message == WORKER_LOST)
            && self.attempt < self.workflow.max_attempts;
        self.fail_lease(
            now,
            "Worker lost; outcome unknown. Check for outside effects before starting another run",
        );
        if replay {
            self.event(now, "engine", WORKER_LOST);
            self.attempt += 1;
            self.status = Status::Queued;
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
                self.spent_cents += out.cost_cents;
                self.lease = None;
                // A patch-only run reports tests_passed false because the tests never ran, so
                // its own check is what decides whether it failed.
                let checks_failed = out.artifact.tests_passed == Some(false)
                    && out.artifact.patch_verified != Some(true);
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
        ensure!(
            note.len() <= 2000
                && (!matches!(decision, Decision::Revise) || !note.trim().is_empty()),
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
            Decision::Revise => self.revise(now, note),
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn claimed_run(adapter: &str) -> Result<(Run, Job)> {
        let mut run = Run::new(
            Workflow {
                memory: false,
                name: "Coding".into(),
                description: String::new(),
                steps: vec![Step::Agent {
                    name: "Edit".into(),
                    adapter: adapter.into(),
                    instruction: "Apply the change".into(),
                    prompt: None,
                    skills: vec![],
                    ceiling_cents: 3,
                }],
                rework_from: 0,
                max_attempts: 1,
                budget_cents: 3,
            },
            "owner".into(),
            "reviewer".into(),
            "central".into(),
            "Fix a problem".into(),
            10,
        )?;
        let job = run.claim(20, 3).unwrap();
        Ok((run, job))
    }

    #[test]
    fn only_evolve_may_renew_through_a_long_experiment() -> Result<()> {
        let (mut run, job) = claimed_run("evolve")?;
        let deadline = 20 + 46_800;
        assert_eq!(run.lease.as_ref().unwrap().expires_at, 140);
        for now in (55..deadline).step_by(35) {
            run.renew(now, &job.lease_id)?;
        }
        assert_eq!(run.lease.as_ref().unwrap().expires_at, deadline);
        assert!(run.renew(deadline, &job.lease_id).is_err());
        let (mut idle, job) = claimed_run("evolve")?;
        assert!(idle.renew(140, &job.lease_id).is_err());
        let (other, _) = claimed_run("demo")?;
        assert_eq!(other.lease.unwrap().renew_until, Some(1220));
        Ok(())
    }

    #[test]
    fn coding_lease_keeps_the_worker_deadline_and_reports_its_expiry() -> Result<()> {
        let (mut run, job) = claimed_run("hermes-coding")?;
        let lease = run.lease.as_mut().unwrap();
        // The trusted Python worker pins this metadata in the shared store.
        lease.renew_until = Some(lease.claimed_at.unwrap() + 2700);
        lease.agent_seconds = Some(2700);
        lease.account = Some("a1".into());
        for now in (50..2720).step_by(30) {
            run.renew(now, &job.lease_id)?;
        }
        assert_eq!(run.lease.as_ref().unwrap().expires_at, 2720);
        assert!(run.renew(2720, &job.lease_id).is_err());
        assert!(run
            .complete(2720, &job.lease_id, Err("late".into()))
            .is_err());
        run.fail_lease(2720, "Lease expired");
        assert_eq!(run.status, Status::Failed);
        assert_eq!(run.spent_cents, 3);
        assert_eq!(
            run.events.last().unwrap().message,
            "Coding run lease expired (account: a1, limit: agent_seconds=2700)"
        );
        Ok(())
    }
}
