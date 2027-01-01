#[path = "identity/mod.rs"]
mod identity;
#[path = "pilot.rs"]
pub(crate) mod pilot;
use crate::{
    config::{matches_token, Config, User},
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
use flywheel_adapters::validate_artifact;
use flywheel_engine::{AgentPhase, Job, Receipt, Run, Step, Workflow};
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
    pub memory: Option<crate::memory::Broker>,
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
                    .chain(u.central_token.iter())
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
    if u.central_token
        .as_ref()
        .is_some_and(|t| matches_token(t, token))
    {
        return "central".into();
    }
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
        "metrics.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/metrics.js"),
        ),
        "extensions.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/extensions.js"),
        ),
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
        "publishing.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/publishing.js"),
        ),
        "folder-picker.js" => (
            "text/javascript; charset=utf-8",
            include_bytes!("../../../ui/assets/folder-picker.js"),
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
        "jetbrains-mono-400.woff2" => (
            "font/woff2",
            include_bytes!("../../../ui/assets/jetbrains-mono-400.woff2"),
        ),
        "jetbrains-mono-500.woff2" => (
            "font/woff2",
            include_bytes!("../../../ui/assets/jetbrains-mono-500.woff2"),
        ),
        "favicon.svg" => (
            "image/svg+xml",
            include_bytes!("../../../ui/assets/favicon.svg"),
        ),
        "flywheel-mark.svg" => (
            "image/svg+xml",
            include_bytes!("../../../ui/assets/flywheel-mark.svg"),
        ),
        "flywheel-mark-compact.svg" => (
            "image/svg+xml",
            include_bytes!("../../../ui/assets/flywheel-mark-compact.svg"),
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
    let history = h.store.history(&u.id, None).map_err(db_error)?;
    let approvals = if u.role.review() {
        h.store.approvals(&u.id).map_err(db_error)?
    } else {
        Vec::new()
    };
    let users = h
        .config
        .users
        .iter()
        .filter(|v| v.role.review())
        .map(|v| v.id.as_str())
        .collect::<Vec<_>>();
    let mut adapters = h
        .config
        .adapters
        .iter()
        .map(|(id, a)| (id.clone(), a.charge()))
        .collect::<std::collections::BTreeMap<_, _>>();
    let profile: Option<Value> = env::var_os("FLYWHEEL_BUILD_PROFILE")
        .and_then(|p| std::fs::read(p).ok())
        .and_then(|b| serde_json::from_slice(&b).ok());
    let mut templates = h.store.templates().map_err(db_error)?;
    if let Some(p) = profile.filter(|p| p["enabled"] == true && p["principal"] == u.id) {
        adapters.insert(
            "pilot-native".into(),
            serde_json::from_value(p["budget_cents"].clone()).map_err(bad)?,
        );
    } else {
        templates.retain(|t| {
            !t.workflow
                .steps
                .iter()
                .any(|s| matches!(s,Step::Agent{adapter,..} if adapter=="pilot-native"))
        });
    }
    Ok(Json(
        json!({"user":{"id":u.id,"role":u.role,"has_central":u.central_token.is_some(),"has_runner":u.worker_token.is_some(),"has_cloud":u.cloud_token.is_some(),"budget_cents":u.budget_cents},
        "memory_available":h.memory.is_some(),"templates":templates,"runs":history["runs"],"before":history["before"],"approvals":approvals,"reviewers":users,"adapters":adapters}),
    ))
}
#[derive(Deserialize)]
struct HistoryPage {
    before: Option<i64>,
}
async fn history(
    State(h): State<Hub>,
    headers: HeaderMap,
    Query(page): Query<HistoryPage>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    Ok(Json(h.store.history(&u.id, page.before).map_err(db_error)?))
}
async fn outcomes(
    State(h): State<Hub>,
    headers: HeaderMap,
    Query(filter): Query<crate::outcomes::Filter>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    filter.validate().map_err(bad)?;
    let rows = h.store.outcomes(&u.id, &filter).map_err(db_error)?;
    Ok(Json(rows))
}
#[derive(Deserialize)]
struct MemoryPage {
    lesson: Option<i64>,
    before: Option<i64>,
}
async fn lessons(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(template): Path<String>,
    Query(q): Query<MemoryPage>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    let broker = h.memory.as_ref().ok_or_else(memory_unavailable)?;
    Ok(Json(
        broker
            .call(
                "list",
                json!({"owner":u.id,"workflow":template,"before":q.before,"lesson":q.lesson}),
            )
            .await
            .map_err(|_| memory_unavailable())?,
    ))
}
async fn retire(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path((template, id)): Path<(String, i64)>,
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    let broker = h.memory.as_ref().ok_or_else(memory_unavailable)?;
    Ok(Json(
        broker
            .call("retire", json!({"owner":u.id,"workflow":template,"id":id}))
            .await
            .map_err(|_| memory_unavailable())?,
    ))
}
fn memory_unavailable() -> ApiError {
    ApiError(
        StatusCode::SERVICE_UNAVAILABLE,
        "Workflow memory unavailable".into(),
    )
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
    resource_revision: Option<String>,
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
        "central" if u.central_token.is_some() => "central".to_string(),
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
    // Preserve the built-in template identity used by intake and approval checks.
    if let Some(revision) = l.resource_revision {
        let Some(Step::Agent { prompt, skills, .. }) = w.steps.first_mut() else {
            return Err(bad("Expected an agent step"));
        };
        match l.template_id.as_str() {
            "hermes-pr-review" => *prompt = Some(revision),
            "hermes-coding" => skills.push(revision),
            _ => return Err(bad("Use a pinned template for this workflow")),
        }
        h.store
            .tx(|tx| crate::resources::instructions(tx, &w.steps[0]))
            .map_err(bad)?;
    }
    for (index, runtime) in l.runtimes {
        let Some(Step::Agent { adapter, .. }) = w.steps.get_mut(index) else {
            return Err(bad("Runtime overrides require an agent step"));
        };
        let protected = matches!(
            adapter.as_str(),
            "hermes-coding" | "hermes-pr-review" | "evolve"
        );
        if protected && runtime != *adapter {
            return Err(bad("This workflow requires its configured runtime"));
        }
        *adapter = runtime;
    }
    if w.steps
        .iter()
        .any(|s| matches!(s,Step::Agent{adapter,..} if adapter=="pilot-native"))
    {
        return pilot::launch_build(&h, u, &l.brief, &l.reviewer, target, w, l.template_id);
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
    let r = identity::scoped_run(&h, &id, &u.id, false, None).map_err(|_| unavailable())?;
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
) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    let r = identity::scoped_run(&h, &id, &u.id, true, None).map_err(|_| unavailable())?;
    if r.reviewer != u.id || !u.role.review() {
        return Err(denied());
    }
    if h.store.build_for_run(&id).map_err(db_error)? {
        return Err(conflict("Use the revision-bound build decision"));
    }
    let updated = h.store.decide(&id, now(), &u.id, d).map_err(conflict)?;
    Ok(Json(if updated.owner == u.id {
        json!(updated)
    } else {
        json!({"accepted":true,"status":updated.status})
    }))
}
#[derive(Deserialize)]
struct Capabilities {
    adapters: Vec<String>,
    run_id: Option<String>,
}
async fn claim(
    State(h): State<Hub>,
    headers: HeaderMap,
    Json(c): Json<Capabilities>,
) -> Api<Option<Job>> {
    let u = principal(&h, &headers, true)?;
    let target = worker_target(u, &headers);
    let accepts = |id: &str| c.adapters.iter().any(|a| a == id);
    let mut job = h
        .store
        .claim(&target, u, c.run_id.as_deref(), now(), accepts)
        .map_err(db_error)?;
    if let (Some(broker), Some(lease)) = (&h.memory, &mut job) {
        if broker.enrich(lease, &h.store).await.is_err() {
            eprintln!("Workflow memory unavailable for this claim");
        }
    }
    Ok(Json(job))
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
    let run =
        identity::scoped_run(&h, &id, &u.id, false, Some(&target)).map_err(|_| unavailable())?;
    let out = match f.result {
        Ok(mut r) => {
            let Some(Step::Agent { adapter, .. }) = run.workflow.steps.get(run.cursor) else {
                return Err(conflict("Inactive step"));
            };
            if adapter == "hermes-coding" && r.artifact.tests_passed.is_none() {
                return Err(bad("Missing verifier result"));
            }
            let adapter = h
                .config
                .adapters
                .get(adapter)
                .ok_or_else(|| bad("Unknown adapter"))?;
            validate_artifact(&r.artifact).map_err(bad)?;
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
#[serde(deny_unknown_fields)]
struct Progress {
    lease_id: String,
    phase: AgentPhase,
}
async fn progress(
    State(h): State<Hub>,
    headers: HeaderMap,
    Path(id): Path<String>,
    Json(update): Json<Progress>,
) -> Api<Value> {
    let u = principal(&h, &headers, true)?;
    let target = worker_target(u, &headers);
    identity::scoped_run(&h, &id, &u.id, false, Some(&target)).map_err(|_| unavailable())?;
    h.store
        .progress(&id, &target, now(), &update.lease_id, update.phase)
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
    let target = worker_target(u, &headers);
    identity::scoped_run(&h, &id, &u.id, false, Some(&target)).map_err(|_| unavailable())?;
    h.store
        .renew(&id, &target, now(), &beat.lease_id)
        .map_err(conflict)?;
    Ok(Json(json!({"renewed":true})))
}
async fn demand(State(h): State<Hub>, headers: HeaderMap) -> Api<Vec<Value>> {
    let u = principal(&h, &headers, true)?;
    Ok(Json(
        h.store
            .demand(&worker_target(u, &headers), u)
            .map_err(db_error)?,
    ))
}
pub async fn start() -> Result<()> {
    let mode = env::args().nth(1).unwrap_or_default();
    let (router, default) = match mode.as_str() {
        "runtime" => return local::runtime().await,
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
                memory: crate::memory::Broker::configured()?,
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
            let api = Router::new()
                .route("/api/state", get(state))
                .route("/api/resources", get(resources).post(save_resource))
                .route("/api/memory/{template}", get(lessons))
                .route("/api/memory/{template}/{id}/retire", post(retire))
                .route("/api/outcomes", get(outcomes))
                .route("/api/templates", post(import))
                .route("/api/runs", get(history).post(launch))
                .route("/api/runs/{id}", get(detail))
                .route("/api/runs/{id}/stop", post(stop_coding))
                .route("/api/runs/{id}/decision", post(decide))
                .merge(pilot::routes())
                .route("/api/worker/demand", get(demand))
                .route("/api/worker/claim", post(claim))
                .route("/api/worker/{id}/progress", post(progress))
                .route("/api/worker/{id}/renew", post(renew))
                .route("/api/worker/{id}/finish", post(finish));
            let api=identity::configure(api,&h)?.with_state(h);
            (ui("Central").merge(api), "127.0.0.1:7400")
        }
        "local" => (ui("Local").merge(local::routes()?), "127.0.0.1:7401"),
        _ => anyhow::bail!("Usage: flywheel hub | flywheel local | flywheel runtime | flywheel task (see README.md)"),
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

#[cfg(test)]
mod tests {
    use super::*;

    async fn serve(name: &str) -> Response {
        ui_asset(Path(name.to_string())).await
    }

    /// The console's mark ships as three SVG files under ui/assets. Each has to
    /// be in the match above, or the page asks for a file the server answers 404.
    #[tokio::test]
    async fn the_console_mark_is_served() {
        for name in [
            "favicon.svg",
            "flywheel-mark.svg",
            "flywheel-mark-compact.svg",
        ] {
            let res = serve(name).await;
            assert_eq!(res.status(), StatusCode::OK, "/assets/{name} is not served");
            let kind = res
                .headers()
                .get(header::CONTENT_TYPE)
                .and_then(|v| v.to_str().ok());
            assert_eq!(
                kind,
                Some("image/svg+xml"),
                "/assets/{name} has the wrong type"
            );
            let body = axum::body::to_bytes(res.into_body(), usize::MAX)
                .await
                .unwrap();
            assert!(
                body.starts_with(b"<svg"),
                "/assets/{name} does not start with an SVG root"
            );
        }
    }

    /// Every asset the console page, stylesheet and script ask for has to
    /// answer 200. This is the check that would have caught the mark returning
    /// 404 after it was added to ui/assets without a match arm here, and it
    /// covers the nine modules app.js imports from the same directory.
    #[tokio::test]
    async fn every_asset_the_console_asks_for_is_served() {
        let mut checked = 0;
        for source in [
            include_str!("../../../ui/index.html"),
            include_str!("../../../ui/style.css"),
            include_str!("../../../ui/app.js"),
        ] {
            for chunk in source.split("/assets/").skip(1) {
                let name: String = chunk
                    .chars()
                    .take_while(|&c| c.is_ascii_alphanumeric() || matches!(c, '.' | '-' | '_'))
                    .collect();
                if name.is_empty() {
                    continue;
                }
                checked += 1;
                assert_eq!(
                    serve(&name).await.status(),
                    StatusCode::OK,
                    "/assets/{name} is used by the console but not served"
                );
            }
        }
        assert!(checked > 0, "expected the console to reference some assets");
    }
}
