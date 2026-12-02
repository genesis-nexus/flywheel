//! Opt-in Jira build admission and revision-bound, authenticated hub views.
use super::*;
use crate::store::{
    builds::{canonical_digest, Authority, EventSource, Identity},
    load, write,
};
use anyhow::{anyhow, ensure};
use flywheel_engine::Status;
use rusqlite::{params, OptionalExtension, Transaction};

pub fn routes() -> Router<Hub> {
    Router::new()
        .route("/api/builds", get(list))
        .route("/api/builds/{id}", get(view))
        .route("/api/builds/{id}/events", get(events))
        .route("/api/builds/{id}/artifact", get(artifact))
        .route("/api/builds/{id}/cancel", post(cancel))
        .route("/api/builds/{id}/decision", post(decision))
        .route("/api/publisher/builds", get(queue))
        .route("/api/publisher/builds/{id}/journal", get(worker_journal))
        .route("/api/publisher/builds/{id}", post(update))
        .route("/api/worker/builds", get(queue))
        .route("/api/worker/builds/{id}/journal", get(worker_journal))
        .route("/api/worker/builds/{id}/memory", get(build_recall))
        .route("/api/worker/builds/{id}", post(update))
}

pub(super) fn launch_build(
    h: &Hub,
    u: &User,
    brief: &str,
    reviewer: &str,
    target: String,
    mut workflow: Workflow,
    template: String,
) -> Api<Run> {
    let profile: Value = serde_json::from_slice(
        &std::fs::read(env::var("FLYWHEEL_BUILD_PROFILE").map_err(|_| denied())?)
            .map_err(|_| denied())?,
    )
    .map_err(bad)?;
    if profile["enabled"] != true || profile["principal"] != u.id || profile["target"] != target {
        return Err(denied());
    }
    h.store.tx(|tx|{
        let (id,snap,spec):(String,String,String)=tx.query_row(
            "SELECT d.id,d.snapshot,s.spec FROM intake_dispatch d JOIN intake_items i ON i.id=d.item JOIN intake_sources s ON s.id=i.source
             WHERE d.brief=? AND d.owner=? AND d.actor=? AND d.template=? AND d.target=? AND d.reviewer=?",
             params![brief,u.id,u.id,template,target,reviewer],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?)))?;
        if let Some(run)=tx.query_row("SELECT snapshot FROM runs WHERE id=? AND owner=?",params![id,u.id],|r|r.get::<_,String>(0)).optional()? {
            return Ok(serde_json::from_str(&run)?);
        }
        let source:Value=serde_json::from_str(&snap)?;
        let mapping:Value=serde_json::from_str(&spec)?;
        ensure!(mapping["kind"]=="jira" && mapping["repository"]==profile["repository"] && mapping["connection"]==profile["connection"],"Source outside build profile");
        let criteria=profile["criteria"].as_array().context("Missing criteria")?;
        ensure!(!criteria.is_empty(),"Missing criteria");
        for c in criteria {
            let assertion=c["assertion"].as_str().context("Missing criterion")?;
            ensure!(source["body"].as_str().unwrap_or("").contains(assertion) && brief.contains(assertion),"Confirm source criteria");
        }
        let cap:u32=serde_json::from_value(profile["budget_cents"].clone())?;
        let steps=&mut workflow.steps;
        ensure!(matches!(steps.as_slice(),[Step::Agent{adapter,..},Step::Evaluate{..},Step::Approval{..}] if adapter=="pilot-native"),"Use the repository build workflow");
        if let Step::Agent{ceiling_cents,..}=&mut steps[0]{*ceiling_cents=(*ceiling_cents).min(cap);}
        workflow.budget_cents=workflow.budget_cents.min(cap);
        let mut run=Run::new(workflow,u.id.clone(),reviewer.into(),target,brief.into(),now())?;
        run.id=id.clone();run.template_id=Some(template);
        write(tx,&run)?;
        let inputs=json!({"principal":u.id,"run_id":id,"step_id":"fix","repository":profile["repository"],
            "source_id":format!("jira/{}",source["evidence"]["issue"].as_str().context("Missing Jira issue")?),
            "source_revision":source["revision"],"base_ref":profile["base_ref"],"base_sha":profile["base_sha"],
            "runtime_digest":profile["image"],"backend_id":"pilot-native","criteria":criteria,
            "contract_digest":canonical_digest(&json!(criteria))?,"budget_cents":cap,
            "evidence_audience":{"owner":u.id,"reviewer":reviewer},"publication_audience":profile["publication_audience"]});
        let identity=json!({"operation_id":id,"input_digest":canonical_digest(&inputs)?,"principal":u.id,"repository":inputs["repository"],"backend_id":"pilot-native"});
        let submit=json!({"protocol":"flywheel.build.v1","kind":"submit","identity":identity,"inputs":inputs});
        Store::admit_build_tx(tx,u,Authority::Native,&submit,now()+1800)?;
        tx.execute("INSERT INTO build_decisions VALUES(?, '', 'unavailable','')",[id])?;
        Ok(run)
    }).map(Json).map_err(conflict)
}

impl Store {
    pub(crate) fn build_for_run(&self, id: &str) -> Result<bool> {
        self.tx(|tx| {
            Ok(tx.query_row(
                "SELECT EXISTS(SELECT 1 FROM build_assignments WHERE run_id=?)",
                [id],
                |r| r.get(0),
            )?)
        })
    }
}

pub(crate) fn projection(tx: &Transaction<'_>, actor: &str, id: &str) -> Result<Option<Value>> {
    let row=tx.query_row("SELECT a.state,d.head,d.decision,d.observed FROM build_assignments a JOIN build_decisions d ON d.operation=a.operation
        WHERE a.operation=? AND (a.owner=? OR json_extract(a.state,'$.inputs.evidence_audience.reviewer')=?)",
        params![id,actor,actor],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?))).optional()?;
    let Some((s, head, decision, observed)) = row else {
        return Ok(None);
    };
    let s: Value = serde_json::from_str(&s)?;
    let i = &s["inputs"];
    let owner = i["principal"] == actor;
    if !owner && decision != "pending" {
        return Ok(None);
    }
    let stale = decision == "stale";
    let action = if stale {
        json!("Validate the changed head and request a new decision.")
    } else {
        s["receipts"]
            .as_object()
            .and_then(|r| r.values().find(|v| v["status"] != "confirmed"))
            .map(|v| v["operator_action"].clone())
            .unwrap_or(Value::Null)
    };
    let status = s["outcome"].as_str().unwrap_or("in_progress");
    let lane = match (decision.as_str(), status) {
        ("approved", _) | (_, "no_change") => "Done",
        ("pending" | "requested_approved" | "requested_rejected", _) => "In review",
        ("stale" | "rejected", _) | (_, "awaiting_reconciliation" | "failed" | "cancelled") => {
            "Blocked"
        }
        _ => "In progress",
    };
    let mut v = json!({"protocol":"flywheel.build.v1","operation_id":id,"repository":i["repository"],"criteria":i["criteria"],
        "publication_audience":i["publication_audience"],"base_sha":i["base_sha"],"head_sha":if stale{json!(observed)}else{s["head_sha"].clone()},
        "validation":if stale{None}else{s["proofs"].as_object().and_then(|p|p.values().next())},
        "decision":{"reviewer":i["evidence_audience"]["reviewer"],"state":decision,"head_sha":if head.is_empty(){Value::Null}else{json!(head)}},
        "lane":lane,"status":if stale{"validation_required"}else{status},"draft_pr_number":if stale {Value::Null} else {s["receipts"]["draft_pr"]["draft_pr_number"].clone()},
        "operator_action":action});
    v["memory_enabled"] = tx
        .query_row(
            "SELECT coalesce(json_extract(snapshot,'$.workflow.memory'),0) FROM runs WHERE id=?",
            [id],
            |r| r.get::<_, bool>(0),
        )?
        .into();
    if owner {
        if let Some((head,checks,action))=tx.query_row("SELECT head,checks,action FROM pr_tracking WHERE operation=? AND owner=? AND applied>0",
                params![id,actor],|r|Ok((r.get::<_,Option<String>>(0)?,r.get::<_,String>(1)?,r.get::<_,Option<String>>(2)?))).optional()?{
            v["check_head"]=json!(head);
            v["checks"]=serde_json::from_str(&checks)?;
            v["followup_action"]=json!(action);
            let mut stmt=tx.prepare("SELECT head,round,ceiling,state,proof FROM pr_followups WHERE operation=? ORDER BY round")?;
            let rows=stmt.query_map([id],|r|Ok(json!({"head":r.get::<_,String>(0)?,"round":r.get::<_,u32>(1)?,
                "reserved_cents":r.get::<_,u32>(2)?,"state":r.get::<_,String>(3)?,"evidence":r.get::<_,Option<String>>(4)?})))?;
            v["followups"]=json!(rows.collect::<rusqlite::Result<Vec<_>>>()?);
        }
        for k in ["source_id", "source_revision"] {
            v[k] = i[k].clone();
        }
        v["owner"] = i["principal"].clone();
        v["reported_cents"] = s["reported_cents"].clone();
        v["reserved_cents"] = s["budget_cents"].clone();
    }
    Ok(Some(v))
}

async fn list(State(h): State<Hub>, headers: HeaderMap) -> Api<Vec<Value>> {
    let u = principal(&h, &headers, false)?;
    h.store.tx(|tx|{
        let mut q=tx.prepare("SELECT operation FROM build_assignments WHERE owner=?1 OR json_extract(state,'$.inputs.evidence_audience.reviewer')=?1")?;
        let mut out=vec![];
        for id in q.query_map([&u.id],|r|r.get::<_,String>(0))? {if let Some(v)=projection(tx,&u.id,&id?)?{out.push(v);}} Ok(out)
    }).map(Json).map_err(db_error)
}
async fn view(State(h): State<Hub>, headers: HeaderMap, Path(id): Path<String>) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    h.store
        .tx(|tx| projection(tx, &u.id, &id)?.context("Unavailable"))
        .map(Json)
        .map_err(|_| unavailable())
}
fn identity(h: &Hub, owner: &str, id: &str, target: Option<&str>) -> Result<Identity> {
    h.store.tx(|tx|{let raw:String=tx.query_row("SELECT json_extract(a.state,'$.identity') FROM build_assignments a JOIN runs r ON r.id=a.run_id
        WHERE a.owner=?1 AND operation=?2 AND (?3 IS NULL OR r.target=?3)",params![owner,id,target],|r|r.get(0))?;Ok(serde_json::from_str(&raw)?)})
}
async fn events(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
) -> Api<Vec<Value>> {
    let u = principal(&h, &headers, false)?;
    let key = identity(&h, &u.id, &id, None).map_err(|_| unavailable())?;
    h.store
        .build_events(&key, 0, 10000)
        .map(Json)
        .map_err(db_error)
}
async fn artifact(State(h): State<Hub>, headers: HeaderMap, Path(id): Path<String>) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    let key = identity(&h, &u.id, &id, None).map_err(|_| unavailable())?;
    let s = h.store.build_state(&key).map_err(db_error)?;
    Ok(Json(json!({"head_sha":s.head_sha,"receipts":s.receipts})))
}
async fn cancel(State(h): State<Hub>, headers: HeaderMap, Path(id): Path<String>) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    let key = identity(&h, &u.id, &id, None).map_err(|_| unavailable())?;
    h.store
        .cancel_build(&key, "Owner requested cancellation")
        .map_err(conflict)?;
    Ok(Json(json!({"accepted":true})))
}
async fn decision(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
    Json(msg): Json<Value>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    if !u.role.review() {
        return Err(denied());
    }
    h.store.tx(|tx|{
        let head=msg["head_sha"].as_str().context("Missing head")?;
        let requested=match msg["decision"].as_str(){Some("approved")=>"requested_approved",Some("rejected")=>"requested_rejected",_=>return Err(anyhow!("Unknown decision"))};
        ensure!(tx.execute("UPDATE build_decisions SET decision=? WHERE operation=? AND head=? AND observed=? AND decision='pending'
            AND operation IN (SELECT operation FROM build_assignments WHERE json_extract(state,'$.inputs.evidence_audience.reviewer')=?)",
            params![requested,id,head,head,u.id])?==1,"Unavailable decision");
        if requested=="requested_approved" {
            crate::memory::build_review(tx,&id,head,msg["note"].as_str().unwrap_or(""),now())?;
        }
        Ok(json!({"accepted":true}))
    }).map(Json).map_err(|_|unavailable())
}
async fn queue(State(h): State<Hub>, headers: HeaderMap) -> Api<Vec<Value>> {
    let u = principal(&h, &headers, true)?;
    let target = worker_target(u, &headers);
    h.store.tx(|tx|{
        let mut stmt=tx.prepare("SELECT a.submission,a.state,d.decision FROM build_assignments a JOIN runs r ON r.id=a.run_id
            JOIN build_decisions d ON d.operation=a.operation WHERE a.owner=? AND r.target=? ORDER BY a.rowid")?;
        let mut jobs=vec![];
        for row in stmt.query_map(params![u.id,target],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?)))?{
            let (sub,state,decision)=row?;
            if headers.get("x-flywheel-internal-scope").is_some_and(|v|v=="publisher"){
                let s:Value=serde_json::from_str(&state)?;
                if s["intent"].is_null(){continue;}
                let submit:Value=serde_json::from_str(&sub)?;
                jobs.push(json!({"submit":{"identity":submit["identity"],"inputs":{"principal":u.id,"base_ref":submit["inputs"]["base_ref"]}},
                    "state":{"intent":s["intent"],"head_sha":s["head_sha"],"proofs":!s["proofs"].as_object().is_none_or(|v|v.is_empty()),
                    "receipts":s["receipts"],"last_seq":s["last_seq"],"cancellation":s["cancellation"]}}));
                continue;
            }
            jobs.push(json!({"submit":serde_json::from_str::<Value>(&sub)?,"state":serde_json::from_str::<Value>(&state)?,"decision":decision}));
        } Ok(jobs)
    }).map(Json).map_err(db_error)
}
async fn update(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
    Json(msg): Json<Value>,
) -> Api<Value> {
    let u = principal(&h, &headers, true)?;
    if env::var_os("FLYWHEEL_IDENTITY_PROFILE").is_some() {
        let publishes = match msg["action"].as_str() {
            Some("event") => msg["event"]["kind"] == "effect_receipt",
            Some("observed") => msg["head_sha"].as_str().is_some_and(|v| !v.is_empty()),
            _ => false,
        };
        let publisher = headers
            .get("x-flywheel-internal-scope")
            .is_some_and(|s| s == "publisher");
        if publishes != publisher {
            return Err(denied());
        }
    }
    let target = worker_target(u, &headers);
    let key = identity(&h, &u.id, &id, Some(&target)).map_err(|_| unavailable())?;
    match msg["action"].as_str() {
        Some("event") => {
            let s = h.store.build_state(&key).map_err(db_error)?;
            let source = if s.intent.is_some() || s.terminal() {
                EventSource::Reconciler
            } else {
                EventSource::NativeWorker
            };
            h.store
                .apply_build_event(&key, source, &msg["event"], now())
                .map_err(conflict)?;
        }
        Some("renew") => {
            let s = h.store.build_state(&key).map_err(db_error)?;
            h.store
                .renew_build(&key, s.attempt, now(), now() + 1800)
                .map_err(conflict)?;
        }
        Some("observed") => {
            h.store.tx(|tx|{
            let mut run=load(tx,&id)?;
            let raw:String=tx.query_row("SELECT state FROM build_assignments WHERE operation=?",[&id],|r|r.get(0))?;
            let state:Value=serde_json::from_str(&raw)?;
            let status=state["outcome"].as_str().context("No backend outcome")?;
            if status=="awaiting_reconciliation"{return Ok(());}
            if status=="verified_draft_pr" {
                ensure!(env::var_os("FLYWHEEL_IDENTITY_PROFILE").is_none() || headers.get("x-flywheel-internal-scope").is_some_and(|v|v=="publisher"),"Publisher observation required");
                let head=state["head_sha"].as_str().context("No head")?;
                let observed=msg["head_sha"].as_str().context("Missing observed head")?;
                let old:String=tx.query_row("SELECT decision FROM build_decisions WHERE operation=?",[&id],|r|r.get(0))?;
                let decision=if msg["matches"]==false || head!=observed || old=="stale" {"stale"} else {match old.as_str(){"unavailable"=>"pending","requested_approved"=>"approved","requested_rejected"=>"rejected",s=>s}};
                tx.execute("UPDATE build_decisions SET head=?,decision=?,observed=? WHERE operation=?",params![head,decision,observed,id])?;
                run.status=match decision{"approved"=>Status::Completed,"rejected"|"stale"=>Status::Rejected,_=>Status::Review};
                run.cursor=if decision=="approved"{run.workflow.steps.len()}else{2};
                let pr=&state["receipts"]["draft_pr"]["draft_pr_number"];
                tx.execute("INSERT OR IGNORE INTO outcomes(run_id,ordinal,repository,pr_number,label,url,workflow,step,attempt,produced_at)
                    VALUES(?,0,?,?,?,NULL,?,'Build pinned revision',1,?)",params![id,key.repository.to_ascii_lowercase(),pr.as_u64(),format!("Draft PR #{}",pr),run.workflow.name,now()])?;
            }else{run.status=if status=="no_change"{Status::Completed}else{Status::Failed};}
            write(tx,&run)?;
            Ok(())
        }).map_err(conflict)?;
        }
        _ => return Err(bad("Unknown worker action")),
    };
    Ok(Json(json!({"accepted":true})))
}

async fn worker_journal(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
) -> Api<Vec<Value>> {
    let u = principal(&h, &headers, true)?;
    let key =
        identity(&h, &u.id, &id, Some(&worker_target(u, &headers))).map_err(|_| unavailable())?;
    h.store
        .build_events(&key, 0, 10000)
        .map(|mut rows| {
            if headers
                .get("x-flywheel-internal-scope")
                .is_some_and(|v| v == "publisher")
            {
                rows.retain(|e| e["kind"] == "publish_intent");
            }
            Json(rows)
        })
        .map_err(db_error)
}

async fn build_recall(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
) -> Api<Value> {
    let u = principal(&h, &headers, true)?;
    let target = worker_target(u, &headers);
    let key = identity(&h, &u.id, &id, Some(&target)).map_err(|_| unavailable())?;
    let Some(broker) = h.memory.as_ref() else {
        return Ok(Json(json!([])));
    };
    let s = h.store.build_state(&key).map_err(db_error)?;
    if s.last_seq != 0 || s.cancellation.is_some() || s.deadline <= now() || s.outcome.is_some() {
        return Ok(Json(json!([])));
    }
    let run = super::identity::scoped_run(&h, &id, &u.id, false, Some(&target))
        .map_err(|_| unavailable())?;
    if !run.workflow.memory || run.template_id.is_none() {
        return Ok(Json(json!([])));
    }
    let request = json!({"run":id,"owner":u.id,"target":target,"attempt":s.attempt});
    let value = broker
        .call("build-recall", request)
        .await
        .unwrap_or_else(|_| json!([]));
    let hints: Vec<flywheel_engine::MemoryHint> = serde_json::from_value(value).unwrap_or_default();
    if hints.len() > 5 || hints.iter().map(|h| h.text.len()).sum::<usize>() > 2400 {
        return Ok(Json(json!([])));
    }
    Ok(Json(json!(hints)))
}
