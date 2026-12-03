use crate::{
    config::{matches_token, Config, Role, User},
    local,
    store::{Review, Store},
};
use anyhow::{Context, Result};
use axum::{
    extract::{DefaultBodyLimit, Path, Query, State},
    http::{header, HeaderMap, StatusCode},
    response::{Html, IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use flywheel_adapters::client;
use flywheel_engine::{Job, Receipt, Run, Step, Workflow};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    env,
    net::SocketAddr,
    path::PathBuf,
    sync::Arc,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
#[derive(Clone)]
pub struct Hub {
    pub store: Arc<Store>,
    pub config: Arc<Config>,
}
struct ApiError(StatusCode, String);
impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"error":self.1}))).into_response()
    }
}
type Api<T> = std::result::Result<Json<T>, ApiError>;
fn bad(e: impl ToString) -> ApiError {
    ApiError(StatusCode::BAD_REQUEST, e.to_string())
}
fn conflict(e: impl ToString) -> ApiError {
    ApiError(StatusCode::CONFLICT, e.to_string())
}
fn denied() -> ApiError {
    ApiError(StatusCode::FORBIDDEN, "Permission denied".into())
}
fn unavailable() -> ApiError {
    ApiError(StatusCode::NOT_FOUND, "Run unavailable".into())
}
fn db_error(e: anyhow::Error) -> ApiError {
    eprintln!("Storage operation failed: {e}");
    ApiError(
        StatusCode::INTERNAL_SERVER_ERROR,
        "Storage unavailable".into(),
    )
}
fn principal<'a>(
    hub: &'a Hub,
    h: &HeaderMap,
    worker: bool,
) -> std::result::Result<&'a User, ApiError> {
    let token = h
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .unwrap_or("");
    hub.config
        .users
        .iter()
        .find(|u| {
            if worker {
                u.worker_token
                    .iter()
                    .chain(u.cloud_token.iter())
                    .any(|t| matches_token(t, token))
            } else {
                matches_token(&u.token, token)
            }
        })
        .ok_or_else(|| {
            ApiError(
                StatusCode::UNAUTHORIZED,
                "Sign in with a valid credential".into(),
            )
        })
}
fn worker_target(u: &User, headers: &HeaderMap) -> String {
    let token = headers
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.strip_prefix("Bearer "))
        .unwrap_or("");
    let pool = if u
        .cloud_token
        .as_ref()
        .is_some_and(|t| matches_token(t, token))
    {
        "fargate"
    } else {
        "local"
    };
    format!("{pool}/{}", u.id)
}
async fn ui_asset(Path(name): Path<String>) -> Response {
    let (kind, bytes): (&str, &[u8]) = match name.as_str() {
        "hub.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/hub.js"),
        ),
        "designer.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/designer.js"),
        ),
        "coding.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/coding.js"),
        ),
        "outcomes.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/outcomes.js"),
        ),
        "figures.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/figures.js"),
        ),
        "interface.woff2" => (
            "font/woff2",
            include_bytes!("../../../ui/assets/interface.woff2"),
        ),
        "editorial.woff2" => (
            "font/woff2",
            include_bytes!("../../../ui/assets/editorial.woff2"),
        ),
        _ => return StatusCode::NOT_FOUND.into_response(),
    };
    ([(header::CONTENT_TYPE, kind)], bytes).into_response()
}
pub fn ui(mode: &'static str) -> Router {
    Router::new()
        .route("/assets/{name}", get(ui_asset))
        .route(
            "/",
            get(|| async { Html(include_str!("../../../ui/index.html")) }),
        )
        .route(
            "/app.js",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/javascript; charset=utf-8")],
                    include_str!("../../../ui/app.js"),
                )
            }),
        )
        .route(
            "/style.css",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/css; charset=utf-8")],
                    include_str!("../../../ui/style.css"),
                )
            }),
        )
        .route(
            "/mode",
            get(move || async move { Json(json!({"mode":mode})) }),
        )
}
async fn state(State(h): State<Hub>, headers: HeaderMap) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    let runs = h
        .store
        .list(&u.id, u.role == Role::Admin, &u.read_owners)
        .map_err(db_error)?;
    let users = h
        .config
        .users
        .iter()
        .filter(|v| v.role.review())
        .map(|v| v.id.as_str())
        .collect::<Vec<_>>();
    let adapters = h
        .config
        .adapters
        .iter()
        .map(|(id, a)| (id, a.charge()))
        .collect::<std::collections::BTreeMap<_, _>>();
    Ok(Json(
        json!({"user":{"id":u.id,"role":u.role,"has_runner":u.worker_token.is_some(),"has_cloud":u.cloud_token.is_some(),"budget_cents":u.budget_cents},
        "templates":h.store.templates().map_err(db_error)?,"runs":runs,"reviewers":users,"adapters":adapters}),
    ))
}
async fn outcomes(
    State(h): State<Hub>,
    headers: HeaderMap,
    Query(filter): Query<crate::outcomes::Filter>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    filter.validate().map_err(bad)?;
    let rows = h
        .store
        .outcomes(&u.id, u.role == Role::Admin, &u.read_owners, &filter)
        .map_err(db_error)?;
    Ok(Json(rows))
}
async fn resources(
    State(h): State<Hub>,
    headers: HeaderMap,
) -> Api<Vec<crate::resources::Revision>> {
    principal(&h, &headers, false)?;
    Ok(Json(crate::resources::list(&h.store).map_err(db_error)?))
}
async fn save_resource(
    State(h): State<Hub>,
    headers: HeaderMap,
    Json(change): Json<crate::resources::Change>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    if !u.role.start() {
        return Err(denied());
    }
    change.validate().map_err(bad)?;
    let revision = crate::resources::save(&h.store, change, &u.id).map_err(conflict)?;
    Ok(Json(json!({"revision": revision})))
}
async fn import(
    State(h): State<Hub>,
    headers: HeaderMap,
    Json(workflow): Json<Workflow>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    if !u.role.start() {
        return Err(denied());
    }
    workflow.validate().map_err(bad)?;
    let id = Uuid::new_v4().to_string();
    h.store.import(&id, &workflow).map_err(bad)?;
    Ok(Json(json!({"id":id})))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Launch {
    template_id: String,
    brief: String,
    reviewer: String,
    target: String,
    #[serde(default)]
    runtimes: std::collections::BTreeMap<usize, String>,
}
async fn launch(State(h): State<Hub>, headers: HeaderMap, Json(l): Json<Launch>) -> Api<Run> {
    let u = principal(&h, &headers, false)?;
    if !u.role.start() {
        return Err(denied());
    }
    let target = match l.target.as_str() {
        "central" => "central".to_string(),
        "fargate" if u.cloud_token.is_some() => format!("fargate/{}", u.id),
        "local" if u.worker_token.is_some() => format!("local/{}", u.id),
        _ => return Err(bad("Unavailable runner target")),
    };
    if !h
        .config
        .users
        .iter()
        .any(|v| v.id == l.reviewer && v.role.review())
    {
        return Err(bad("Unknown reviewer"));
    }
    let mut w = h
        .store
        .templates()
        .map_err(db_error)?
        .into_iter()
        .find(|v| v.id == l.template_id)
        .ok_or_else(|| bad("Unknown template"))?
        .workflow;
    for (index, runtime) in l.runtimes {
        let Some(Step::Agent { adapter, .. }) = w.steps.get_mut(index) else {
            return Err(bad("Runtime overrides require an agent step"));
        };
        let protected = matches!(adapter.as_str(), "hermes-coding" | "hermes-pr-review");
        if protected && runtime != *adapter {
            return Err(bad("The Hermes workflow requires its configured runtime"));
        }
        *adapter = runtime;
    }
    for step in &w.steps {
        if let Step::Agent {
            adapter,
            ceiling_cents,
            ..
        } = step
        {
            let a = h
                .config
                .adapters
                .get(adapter)
                .ok_or_else(|| bad(format!("Register adapter '{adapter}' before launch")))?;
            if a.charge() > *ceiling_cents {
                return Err(bad(format!(
                    "Step ceiling is below the configured charge for '{adapter}'"
                )));
            }
        }
    }
    let mut r = Run::new(w, u.id.clone(), l.reviewer, target, l.brief, now()).map_err(bad)?;
    r.template_id = Some(l.template_id);
    r.advance(now());
    h.store.insert(&r).map_err(db_error)?;
    Ok(Json(r))
}
async fn detail(State(h): State<Hub>, headers: HeaderMap, Path(id): Path<String>) -> Api<Run> {
    let u = principal(&h, &headers, false)?;
    let r = h.store.get(&id).map_err(|_| unavailable())?;
    if u.role != Role::Admin
        && u.id != r.owner
        && u.id != r.reviewer
        && !u.read_owners.contains(&r.owner)
    {
        return Err(unavailable());
    }
    Ok(Json(r))
}
#[derive(Deserialize)]
struct StopCoding {
    attempt: u8,
}
async fn stop_coding(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
    Json(command): Json<StopCoding>,
) -> Api<Run> {
    let u = principal(&h, &headers, false)?;
    let run = h.store.get(&id).map_err(|_| unavailable())?;
    if run.owner != u.id {
        return Err(unavailable());
    }
    Ok(Json(
        h.store
            .stop_coding(&id, now(), &u.id, command.attempt)
            .map_err(conflict)?,
    ))
}
async fn decide(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
    Json(d): Json<Review>,
) -> Api<Run> {
    let u = principal(&h, &headers, false)?;
    let r = h.store.get(&id).map_err(|_| unavailable())?;
    if r.reviewer != u.id || !u.role.review() {
        return Err(denied());
    }
    Ok(Json(
        h.store.decide(&id, now(), &u.id, d).map_err(conflict)?,
    ))
}
#[derive(Deserialize)]
struct Capabilities {
    adapters: Vec<String>,
    run_id: Option<String>,
}
impl Hub {
    fn claim(
        &self,
        target: &str,
        run_id: Option<&str>,
        available: impl Fn(&str) -> bool,
    ) -> Result<Option<Job>> {
        self.store.claim(
            target,
            run_id,
            now(),
            |id| {
                self.config
                    .users
                    .iter()
                    .find(|u| u.id == id)
                    .map(|u| u.budget_cents as u64)
                    .unwrap_or(0)
            },
            available,
        )
    }
}
async fn claim(
    State(h): State<Hub>,
    headers: HeaderMap,
    Json(c): Json<Capabilities>,
) -> Api<Option<Job>> {
    let u = principal(&h, &headers, true)?;
    Ok(Json(
        h.claim(&worker_target(u, &headers), c.run_id.as_deref(), |id| {
            c.adapters.iter().any(|a| a == id)
        })
        .map_err(db_error)?,
    ))
}
#[derive(Serialize, Deserialize)]
pub struct Finish {
    pub lease_id: String,
    pub result: std::result::Result<Receipt, String>,
}
async fn finish(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
    Json(f): Json<Finish>,
) -> Api<Value> {
    let u = principal(&h, &headers, true)?;
    let target = worker_target(u, &headers);
    let run = h.store.get(&id).map_err(|_| unavailable())?;
    if run.target != target {
        return Err(denied());
    }
    let out = match f.result {
        Ok(mut r) => {
            let Some(Step::Agent { adapter, .. }) = run.workflow.steps.get(run.cursor) else {
                return Err(conflict("Inactive step"));
            };
            let adapter = h
                .config
                .adapters
                .get(adapter)
                .ok_or_else(|| bad("Unknown adapter"))?;
            adapter.validate_result(&r.artifact).map_err(bad)?;
            r.cost_cents = adapter.charge();
            Ok(r)
        }
        Err(s) => Err(s.chars().take(300).collect()),
    };
    h.store
        .finish(&id, &target, now(), &f.lease_id, out)
        .map_err(conflict)?;
    Ok(Json(json!({"accepted":true})))
}
#[derive(Deserialize)]
struct Heartbeat {
    lease_id: String,
}
async fn renew(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
    Json(beat): Json<Heartbeat>,
) -> Api<Value> {
    let u = principal(&h, &headers, true)?;
    h.store
        .renew(&id, &worker_target(u, &headers), now(), &beat.lease_id)
        .map_err(conflict)?;
    Ok(Json(json!({"renewed":true})))
}
async fn demand(State(h): State<Hub>, headers: HeaderMap) -> Api<Vec<Value>> {
    let u = principal(&h, &headers, true)?;
    Ok(Json(
        h.store
            .demand(&worker_target(u, &headers))
            .map_err(db_error)?,
    ))
}
async fn central_runner(h: Hub, client: reqwest::Client) {
    loop {
        match h.claim("central", None, |id| h.config.adapters.contains_key(id)) {
            Ok(Some(job)) => {
                let out = crate::worker::execute(&client, &h.config.adapters, &job, || async {
                    h.store.renew(&job.run_id, "central", now(), &job.lease_id)
                })
                .await
                .map_err(|e| e.to_string());
                if let Err(e) = h
                    .store
                    .finish(&job.run_id, "central", now(), &job.lease_id, out)
                {
                    eprintln!("Receipt could not be committed: {e}");
                }
            }
            Ok(None) => tokio::time::sleep(Duration::from_millis(400)).await,
            Err(e) => {
                eprintln!("Queue unavailable: {e}");
                tokio::time::sleep(Duration::from_secs(2)).await;
            }
        }
    }
}
pub async fn start() -> Result<()> {
    let mode = env::args().nth(1).unwrap_or_default();
    let (router, default) = match mode.as_str() {
        "task" => return local::task().await,
        "hub" => {
            let cfg = Config::load()?;
            let path = PathBuf::from(
                env::var("FLYWHEEL_DB").unwrap_or_else(|_| ".flywheel/hub.sqlite".into()),
            );
            if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
                std::fs::create_dir_all(parent)?
            }
            let h = Hub {
                store: Arc::new(Store::open(&path)?),
                config: Arc::new(cfg),
            };
            let sweep = h.clone();
            tokio::spawn(async move {
                loop {
                    if let Err(e) = sweep.store.expire(now()) {
                        eprintln!("Lease sweep failed: {e}");
                    }
                    tokio::time::sleep(Duration::from_secs(5)).await
                }
            });
            tokio::spawn(central_runner(h.clone(), client()?));
            let api = Router::new()
                .route("/api/state", get(state))
                .route("/api/resources", get(resources).post(save_resource))
                .route("/api/outcomes", get(outcomes))
                .route("/api/templates", post(import))
                .route("/api/runs", post(launch))
                .route("/api/runs/{id}", get(detail))
                .route("/api/runs/{id}/stop", post(stop_coding))
                .route("/api/runs/{id}/decision", post(decide))
                .route("/api/worker/demand", get(demand))
                .route("/api/worker/claim", post(claim))
                .route("/api/worker/{id}/finish", post(finish))
                .route("/api/worker/{id}/renew", post(renew))
                .with_state(h);
            (ui("Central").merge(api), "127.0.0.1:7400")
        }
        "local" => (ui("Local").merge(local::routes()?), "127.0.0.1:7401"),
        _ => anyhow::bail!("Usage: flywheel hub | flywheel local | flywheel task (see README.md)"),
    };
    let addr: SocketAddr = env::var("FLYWHEEL_BIND")
        .unwrap_or_else(|_| default.into())
        .parse()
        .context("Invalid bind address")?;
    anyhow::ensure!(
        addr.ip().is_loopback(),
        "Bind to loopback. Expose the hub through a TLS reverse proxy."
    );
    let listener = tokio::net::TcpListener::bind(addr).await?;
    eprintln!("Flywheel {mode} at http://{}", listener.local_addr()?);
    axum::serve(listener, router.layer(DefaultBodyLimit::max(160_000)))
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await?;
    Ok(())
}
