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
                when_changed: vec![],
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
            change_set: None,
            tested_revision: None,
            verification_id: None,
            tests_passed: None,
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

fn routed(paths: Option<&[&str]>) -> Run {
    let definition = include_str!("../../../templates/browser-changes.json");
    let mut w: Workflow = serde_json::from_str(definition).unwrap();
    if let Step::Agent { when_changed, .. } = &mut w.steps[1] {
        *when_changed = vec!["ui/".into(), "index.html".into()];
    }
    let mut r = Run::new(
        w,
        "dev".into(),
        "reviewer".into(),
        "central".into(),
        "Review".into(),
        1,
    )
    .unwrap();
    let source = r.claim(2, 10).unwrap();
    let mut out = receipt("Changed files");
    out.cost_cents = 0;
    out.artifact.change_set = Some(ChangeSet {
        base: "a".repeat(40),
        head: "b".repeat(40),
        paths: paths.map(|names| names.iter().map(|s| s.to_string()).collect()),
    });
    r.complete(3, &source.lease_id, Ok(out)).unwrap();
    r
}

#[test]
fn browser_route_uses_complete_paths_and_directory_boundaries() {
    for (paths, reason) in [
        (Some(&["ui/app.js"][..]), PathMatch::Matched),
        (Some(&["index.html"][..]), PathMatch::Matched),
        (
            Some(&["ui-old/app.js", "docs/index.html"][..]),
            PathMatch::Skipped,
        ),
        (Some(&[][..]), PathMatch::Skipped),
        (None, PathMatch::Incomplete),
    ] {
        let mut run = routed(paths);
        run.advance(4);
        assert_eq!(run.check_routes.len(), 1);
        assert_eq!(run.check_routes[0].reason, reason);
        if reason == PathMatch::Skipped {
            assert_eq!(run.status, Status::Review);
            assert!(run
                .decide(5, "reviewer", 1, 2, Decision::RetryCheck, "Repeat".into())
                .is_err());
            assert_eq!(run.spent_cents, 0);
        } else {
            assert_eq!(run.claim(5, 5).unwrap().adapter, "browser");
        }
    }
}

#[test]
fn browser_retry_keeps_revision_budget_and_review_binding() {
    let mut run = routed(Some(&["ui/page.html"]));
    let job = run.claim(4, 5).unwrap();
    let mut out = receipt("Browser result");
    out.artifact.tested_revision = Some("c".repeat(40));
    assert!(run.complete(5, &job.lease_id, Ok(out.clone())).is_err());
    out.artifact.tested_revision = Some("b".repeat(40));
    run.complete(5, &job.lease_id, Ok(out)).unwrap();
    assert!(run
        .decide(6, "dev", 1, 2, Decision::RetryCheck, "Retry".into())
        .is_err());
    run.decide(6, "reviewer", 1, 2, Decision::RetryCheck, "Retry".into())
        .unwrap();
    assert!(run
        .decide(7, "reviewer", 1, 2, Decision::Approve, "".into())
        .is_err());
    assert_eq!(run.check_routes.last().unwrap().source_attempt, 1);
    let mut resumed: Run = serde_json::from_str(&serde_json::to_string(&run).unwrap()).unwrap();
    let retry = resumed.claim(7, 5).unwrap();
    assert_eq!(
        retry.previous.unwrap().change_set.unwrap().head,
        "b".repeat(40)
    );
    assert_eq!(run.spent_cents, 2);
    assert!(run.claim(7, 4).is_none());
    assert_eq!(run.status, Status::BudgetBlocked);
}
