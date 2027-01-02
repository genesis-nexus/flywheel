use flywheel_engine::*;

fn workflow() -> Workflow {
    Workflow {
        memory: false,
        name: "Review".into(),
        description: String::new(),
        steps: vec![
            Step::Agent {
                name: "Draft".into(),
                adapter: "demo".into(),
                instruction: "Build evidence".into(),
                prompt: None,
                skills: vec![],
                ceiling_cents: 3,
            },
            Step::Evaluate {
                name: "Check".into(),
                min_chars: 5,
                terms: vec!["evidence".into()],
            },
            Step::Approval {
                name: "Decide".into(),
                nudge_after_seconds: 10,
            },
        ],
        rework_from: 0,
        max_attempts: 2,
        budget_cents: 6,
    }
}
fn run() -> Run {
    Run::new(
        workflow(),
        "dev".into(),
        "reviewer".into(),
        "central".into(),
        "Evidence please".into(),
        10,
    )
    .unwrap()
}
fn receipt(body: &str) -> Receipt {
    Receipt {
        cost_cents: 2,
        artifact: Artifact {
            verification_id: None,
            tests_passed: None,
            patch_verified: None,
            repository: None,
            label: "Draft".into(),
            body: body.into(),
            url: None,
        },
    }
}
#[test]
fn revision_preserves_artifacts_and_stale_decision_cannot_approve() {
    let mut r = run();
    let j = r.claim(11, 6).unwrap();
    r.complete(12, &j.lease_id, Ok(receipt("the evidence")))
        .unwrap();
    assert_eq!(r.review_due, Some(22));
    assert!(r
        .decide(12, "dev", 1, 2, Decision::Approve, String::new())
        .is_err());
    r.decide(
        13,
        "reviewer",
        1,
        2,
        Decision::Revise,
        "Explain the evidence".into(),
    )
    .unwrap();
    let second = r.claim(14, 4).unwrap();
    assert_eq!(second.feedback, "Explain the evidence");
    assert_eq!(second.previous.unwrap().body, "the evidence");
    r.complete(
        15,
        &second.lease_id,
        Ok(receipt("here is stronger evidence")),
    )
    .unwrap();
    assert!(r
        .decide(16, "reviewer", 1, 2, Decision::Approve, String::new())
        .is_err());
    r.decide(16, "reviewer", 2, 2, Decision::Approve, String::new())
        .unwrap();
    assert_eq!(r.status, Status::Completed);
    assert_eq!(r.artifacts.len(), 2);
    assert_eq!(r.grades.len(), 2);
    assert_eq!(r.spent_cents, 4);
}
#[test]
fn failing_rubric_reworks_and_terminates_at_limit() {
    let mut r = run();
    for t in [20, 30] {
        let job = r.claim(t, 10).unwrap();
        r.complete(t + 1, &job.lease_id, Ok(receipt("too little")))
            .unwrap();
    }
    assert_eq!(r.status, Status::Failed);
    assert_eq!(r.attempt, 2);
    assert!(r.feedback.contains("Missing term"));
}
#[test]
fn reservations_and_stale_receipts_are_bounded() {
    let mut r = run();
    assert!(r.claim(10, 2).is_none());
    assert_eq!(r.status, Status::BudgetBlocked);
    let mut r = run();
    let job = r.claim(10, 3).unwrap();
    assert!(r.claim(10, 3).is_none());
    assert!(r.complete(12, "wrong", Ok(receipt("evidence"))).is_err());
    assert!(r
        .complete(130, &job.lease_id, Ok(receipt("evidence")))
        .is_err());
    r.fail_lease(131, "Expired");
    assert_eq!(r.status, Status::Failed);
    assert_eq!(r.spent_cents, 3);
}
#[test]
fn invalid_rework_graph_is_rejected() {
    let mut w = workflow();
    w.rework_from = 1;
    assert!(w.validate().is_err());
    w.rework_from = 0;
    w.max_attempts = 0;
    assert!(w.validate().is_err());
}

#[test]
fn renewed_job_preserves_failing_test_evidence_after_original_expiry() {
    let mut r = run();
    let job = r.claim(10, 3).unwrap();
    assert!(r.renew(90, "other").is_err());
    r.renew(90, &job.lease_id).unwrap();
    let mut failed = receipt("The independent verifier returned exit 1");
    failed.artifact.tests_passed = Some(false);
    r.complete(140, &job.lease_id, Ok(failed)).unwrap();
    assert_eq!(r.status, Status::Failed);
    assert_eq!(r.artifacts[0].artifact.tests_passed, Some(false));
    assert_eq!(r.spent_cents, 2);
    assert!(r.review_due.is_none());
    assert!(r.renew(141, &job.lease_id).is_err());
}

#[test]
fn expired_lease_cannot_be_resurrected() {
    let mut r = run();
    let job = r.claim(10, 3).unwrap();
    assert!(r.renew(130, &job.lease_id).is_err());
}

#[test]
fn cancelled_coding_attempt_is_terminal_and_rejects_a_late_receipt() {
    let mut r = run();
    r.template_id = Some("hermes-coding".into());
    let job = r.claim(10, 3).unwrap();
    assert!(r.stop_coding(11, "outsider", 1).is_err());
    assert!(r.stop_coding(11, "dev", 2).is_err());
    r.stop_coding(12, "dev", 1).unwrap();
    r.stop_coding(13, "dev", 1).unwrap();
    assert_eq!(r.status, Status::Cancelled);
    assert_eq!(r.spent_cents, 3);
    assert!(r
        .complete(14, &job.lease_id, Ok(receipt("evidence")))
        .is_err());
    assert!(r.renew(14, &job.lease_id).is_err());
    assert!(r.artifacts.is_empty());
}

fn lost_worker(adapter: &str) -> Run {
    let mut w = workflow();
    let Step::Agent { adapter: a, .. } = &mut w.steps[0] else {
        unreachable!()
    };
    *a = adapter.into();
    w.max_attempts = 3;
    let mut r = Run::new(
        w,
        "dev".into(),
        "reviewer".into(),
        "central".into(),
        "Evidence please".into(),
        10,
    )
    .unwrap();
    r.claim(11, 6).unwrap();
    r
}
#[test]
fn a_lost_coding_worker_gets_one_more_attempt_and_its_old_receipt_is_refused() {
    let mut r = lost_worker("hermes-coding");
    let old = r.lease.as_ref().unwrap().id.clone();
    r.lose_worker(200);
    assert_eq!((r.status, r.attempt, r.spent_cents), (Status::Queued, 2, 3));
    assert!(r.complete(201, &old, Ok(receipt("the evidence"))).is_err());
    let job = r.claim(202, 6).unwrap();
    assert_eq!(job.attempt, 2);
    r.lose_worker(400);
    assert_eq!(r.status, Status::Failed);
}
#[test]
fn a_lost_worker_with_possible_outside_effects_is_not_replayed() {
    let mut r = lost_worker("pilot-http");
    r.lose_worker(200);
    assert_eq!((r.status, r.attempt), (Status::Failed, 1));
    assert!(r.events.last().unwrap().message.contains("outcome unknown"));
}
#[test]
fn a_coding_step_that_used_all_its_time_is_not_replayed() {
    let mut r = lost_worker("hermes-coding");
    let lease = r.lease.as_mut().unwrap();
    lease.expires_at = lease.renew_until.unwrap();
    r.lose_worker(5000);
    assert_eq!(r.status, Status::Failed);
}
