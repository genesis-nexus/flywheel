use crate::{config::registry_valid, server::Finish};
use anyhow::{ensure, Context, Result};
use axum::{
    body::Bytes,
    extract::{OriginalUri, State},
    http::{header, HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use flywheel_adapters::{client, endpoint, Adapter, Registry};
use flywheel_engine::Job;
use serde_json::json;
use std::{env, fs, time::Duration};

#[derive(Clone)]
struct Link {
    base: String,
    client: reqwest::Client,
}
async fn forward(
    State(link): State<Link>,
    OriginalUri(uri): OriginalUri,
    method: Method,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let Some(auth) = headers.get(header::AUTHORIZATION) else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({"error":"Sign in to this workspace"})),
        )
            .into_response();
    };
    let target = uri.path_and_query().map_or(uri.path(), |v| v.as_str());
    let url = format!("{}{}", link.base, target);
    let request = link
        .client
        .request(method, url)
        .header(header::AUTHORIZATION, auth.clone())
        .header(header::CONTENT_TYPE, "application/json")
        .body(body);
    if let Ok(resp) = request.send().await {
        let status = resp.status();
        if let Ok(bytes) = resp.bytes().await {
            return (status, [(header::CONTENT_TYPE, "application/json")], bytes).into_response();
        }
    }
    (
        StatusCode::BAD_GATEWAY,
        Json(json!({"error":"Central server unavailable. Check the connection and refresh."})),
    )
        .into_response()
}
async fn work_once(link: &Link, token: &str, registry: &Registry, id: Option<&str>) -> Result<()> {
    let capabilities = json!({"adapters":registry.keys().collect::<Vec<_>>(),"run_id":id});
    let job = link
        .client
        .post(format!("{}/api/worker/claim", link.base))
        .bearer_auth(token)
        .json(&capabilities)
        .send()
        .await?
        .error_for_status()?
        .json::<Option<Job>>()
        .await?;
    let Some(job) = job else { return Ok(()) };
    let renew_url = format!("{}/api/worker/{}/renew", link.base, job.run_id);
    let progress_url = format!("{}/api/worker/{}/progress", link.base, job.run_id);
    let result = crate::worker::execute(
        &link.client,
        registry,
        &job,
        || async {
            link.client
                .post(&renew_url)
                .bearer_auth(token)
                .timeout(Duration::from_secs(10))
                .json(&json!({"lease_id":job.lease_id}))
                .send()
                .await?
                .error_for_status()?;
            Ok(())
        },
        |phase| {
            let request = link
                .client
                .post(&progress_url)
                .bearer_auth(token)
                .timeout(Duration::from_secs(2))
                .json(&json!({"lease_id":job.lease_id,"phase":phase}));
            async move {
                let _ = request.send().await;
            }
        },
    )
    .await
    .map_err(|e| e.to_string());
    let payload = Finish {
        lease_id: job.lease_id,
        result,
    };
    let url = format!("{}/api/worker/{}/finish", link.base, job.run_id);
    for i in 0..3 {
        match link
            .client
            .post(&url)
            .bearer_auth(token)
            .json(&payload)
            .send()
            .await
        {
            Ok(r) if r.status().is_success() => return Ok(()),
            Ok(r) if r.status() == StatusCode::CONFLICT => {
                anyhow::bail!("Stale receipt; check committed run state")
            }
            _ if i < 2 => tokio::time::sleep(Duration::from_secs(1)).await,
            _ => anyhow::bail!("Receipt unavailable; check the run after reconnection"),
        }
    }
    Ok(())
}
fn connection() -> Result<Link> {
    let base = env::var("FLYWHEEL_CENTRAL_URL").unwrap_or_else(|_| "http://127.0.0.1:7400".into());
    let url = endpoint(&base)?;
    ensure!(
        url.path() == "/",
        "Use a central server origin without a path"
    );
    Ok(Link {
        base: base.trim_end_matches('/').into(),
        client: client()?,
    })
}
fn registry() -> Result<Registry> {
    let registry: Registry = match env::var("FLYWHEEL_LOCAL_ADAPTERS") {
        Ok(path) => {
            serde_json::from_slice(&fs::read(path).context("Read runner adapter registry")?)?
        }
        Err(_) => [("demo".into(), Adapter::Demo)].into_iter().collect(),
    };
    registry_valid(&registry)?;
    Ok(registry)
}
pub async fn task() -> Result<()> {
    let token = env::var("FLYWHEEL_WORKER_TOKEN").context("Set the scoped worker credential")?;
    let id = env::var("FLYWHEEL_RUN_ID").context("Set the assigned run ID")?;
    work_once(&connection()?, &token, &registry()?, Some(&id)).await
}
pub async fn runtime() -> Result<()> {
    let link = connection()?;
    let token = env::var("FLYWHEEL_WORKER_TOKEN").context("Set the scoped worker credential")?;
    let adapters = registry()?;
    loop {
        let result = work_once(&link, &token, &adapters, None).await;
        if result.is_err() {
            eprintln!("Runtime could not reach its queue or commit a receipt");
        }
        tokio::time::sleep(Duration::from_millis(if result.is_ok() {
            650
        } else {
            3500
        }))
        .await;
    }
}
pub fn routes() -> Result<Router> {
    let link = connection()?;
    Ok(Router::new()
        .route("/api/state", get(forward))
        .route("/api/identity/grants", post(forward))
        .route("/api/identity/grants/{id}/revoke", post(forward))
        .route("/api/resources", get(forward).post(forward))
        .route("/api/memory/{template}", get(forward))
        .route("/api/memory/{template}/{id}/retire", post(forward))
        .route("/api/outcomes", get(forward))
        .route("/api/builds", get(forward))
        .route("/api/builds/{id}", get(forward))
        .route("/api/builds/{id}/events", get(forward))
        .route("/api/builds/{id}/artifact", get(forward))
        .route("/api/builds/{id}/cancel", post(forward))
        .route("/api/builds/{id}/decision", post(forward))
        .route("/api/templates", post(forward))
        .route("/api/runs", get(forward).post(forward))
        .route("/api/runs/{id}", get(forward))
        .route("/api/runs/{id}/stop", post(forward))
        .route("/api/runs/{id}/decision", post(forward))
        .with_state(link))
}
