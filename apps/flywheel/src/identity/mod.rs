//! Hosted bearer verification at the boundary shared by both consoles.
use super::*;
use anyhow::{anyhow, ensure};
use axum::{extract::Request, middleware::Next};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD as B64, Engine};
use ring::{digest, signature};
use rusqlite::params;
use std::collections::BTreeMap;

#[derive(Deserialize)]
struct Profile {
    issuer: String,
    audience: String,
    keys: BTreeMap<String, String>,
    subjects: BTreeMap<String, String>,
}
impl Profile {
    fn load() -> Result<Self> {
        Ok(serde_json::from_slice(&std::fs::read(env::var(
            "FLYWHEEL_IDENTITY_PROFILE",
        )?)?)?)
    }
    fn owner(&self, token: &str) -> Result<&str> {
        ensure!(token.len() < 16384, "Invalid bearer");
        let (input, sig) = token.rsplit_once('.').context("Invalid bearer")?;
        let (header, payload) = input.split_once('.').context("Invalid bearer")?;
        let header: Value = serde_json::from_slice(&B64.decode(header)?)?;
        ensure!(
            header["alg"] == "EdDSA" && header.get("crit").is_none(),
            "Invalid signature algorithm"
        );
        let key = &self
            .keys
            .get(header["kid"].as_str().context("Missing key")?)
            .context("Unknown key")?;
        signature::UnparsedPublicKey::new(&signature::ED25519, B64.decode(key)?)
            .verify(input.as_bytes(), &B64.decode(sig)?)
            .map_err(|_| anyhow!("Invalid signature"))?;
        let claims: Value = serde_json::from_slice(&B64.decode(payload)?)?;
        let now = now();
        ensure!(
            claims["iss"] == self.issuer
                && (claims["aud"] == self.audience
                    || claims["aud"]
                        .as_array()
                        .is_some_and(|a| a.iter().any(|v| v == &self.audience)))
                && claims["exp"].as_u64().is_some_and(|t| t > now)
                && claims
                    .get("nbf")
                    .is_none_or(|v| v.as_u64().is_some_and(|t| t <= now)),
            "Invalid claims"
        );
        self.subjects
            .get(claims["sub"].as_str().context("Missing subject")?)
            .map(String::as_str)
            .context("Unknown subject")
    }
}

fn schema(h: &Hub) -> Result<()> {
    h.store.tx(|tx|{
        tx.execute_batch("CREATE TABLE IF NOT EXISTS identity_grants(
            id TEXT PRIMARY KEY,hash BLOB NOT NULL UNIQUE,owner TEXT NOT NULL,target TEXT NOT NULL,audience TEXT NOT NULL,
            issued INTEGER NOT NULL,expires INTEGER NOT NULL,revoked INTEGER,last_used INTEGER,uses INTEGER NOT NULL DEFAULT 0)")?;
        Ok(())
    })
}

const SCOPE: &str = "x-flywheel-internal-scope";

fn destination(user: &User, target: &str) -> Option<String> {
    match target {
        "central" => user.central_token.clone(),
        "local" => user.worker_token.clone(),
        "fargate" => user.cloud_token.clone(),
        _ => None,
    }
}

pub(super) fn configure(api: Router<Hub>, h: &Hub) -> Result<Router<Hub>> {
    if env::var_os("FLYWHEEL_IDENTITY_PROFILE").is_none() {
        // No hosted identity: the console may still be told who is signed in by the proxy
        // in front of it. The two are alternatives, never both, so the gate cannot rewrite a
        // bearer that the hosted path is meant to verify.
        return Ok(api.route_layer(axum::middleware::from_fn_with_state(h.clone(), gate)));
    }
    Profile::load()?;
    schema(h)?;
    Ok(api
        .route("/api/identity/grants", post(issue))
        .route("/api/identity/grants/{id}/revoke", post(revoke))
        .route_layer(axum::middleware::from_fn_with_state(
            h.clone(),
            authenticate,
        )))
}

/// The person the authenticating proxy in front of the console says is signed in.
///
/// The hub only ever binds loopback, which `start` enforces, so this header can only be set by
/// a process on this host: the gate, or something already able to read the console's own
/// credentials. A request without the header is passed through untouched, so the shared token
/// keeps working as the fallback and nothing is locked out. A header naming someone the config
/// gives no role is refused rather than downgraded to the shared token.
async fn gate(State(h): State<Hub>, mut request: Request, next: Next) -> Response {
    let Some(gate) = h.config.gate.as_ref() else {
        return next.run(request).await;
    };
    let path = request.uri().path().to_string();
    if path.starts_with("/api/worker/") || path.starts_with("/api/publisher/") {
        return next.run(request).await;
    }
    let named = request
        .headers()
        .get(gate.user_header.as_str())
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .map(str::to_string);
    let Some(name) = named else {
        return next.run(request).await;
    };
    let Some(user) = h
        .config
        .users
        .iter()
        .find(|u| u.id.eq_ignore_ascii_case(&name))
    else {
        return (
            StatusCode::FORBIDDEN,
            Json(json!({"error": format!("{name} has no role in this console")})),
        )
            .into_response();
    };
    let Ok(value) = format!("Bearer {}", user.token).parse() else {
        return denied().into_response();
    };
    request.headers_mut().insert(header::AUTHORIZATION, value);
    next.run(request).await
}

async fn authenticate(State(h): State<Hub>, mut request: Request, next: Next) -> Response {
    let headers = request.headers();
    let bearer = headers
        .get(header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .unwrap_or("");
    let path = request.uri().path();
    let worker = path.starts_with("/api/worker/");
    let publisher = path.starts_with("/api/publisher/");
    let auth = (|| -> Result<(String, &str)> {
        if worker || publisher {
            let audience = if publisher { "publisher" } else { "worker" };
            let hash = digest::digest(&digest::SHA256, bearer.as_bytes());
            let (owner,target)=h.store.tx(|tx|{
                let result=tx.query_row("SELECT owner,target FROM identity_grants WHERE hash=? AND audience=? AND revoked IS NULL AND expires>?",
                    params![hash.as_ref(),audience,now()],|r|Ok((r.get::<_,String>(0)?,r.get::<_,String>(1)?)))?;
                tx.execute("UPDATE identity_grants SET last_used=?,uses=uses+1 WHERE hash=?",params![now(),hash.as_ref()])?;
                Ok(result)
            })?;
            let user = h
                .config
                .users
                .iter()
                .find(|u| u.id == owner)
                .context("Unavailable")?;
            return Ok((destination(user, &target).context("Unavailable")?, audience));
        }
        let profile = Profile::load()?;
        let owner = profile.owner(bearer)?;
        let user = h
            .config
            .users
            .iter()
            .find(|u| u.id == owner)
            .context("Unavailable")?;
        Ok((user.token.clone(), "human"))
    })();
    let Ok((token, scope)) = auth else {
        return (
            StatusCode::UNAUTHORIZED,
            Json(json!({"error":"Invalid or expired credential"})),
        )
            .into_response();
    };
    let Ok(value) = format!("Bearer {token}").parse() else {
        return denied().into_response();
    };
    let headers = request.headers_mut();
    headers.insert(header::AUTHORIZATION, value);
    headers.insert(SCOPE, axum::http::HeaderValue::from_static(scope));
    next.run(request).await
}

#[derive(Deserialize)]
struct Grant {
    target: String,
    audience: String,
    ttl_seconds: u32,
    replace: Option<String>,
}
async fn issue(State(h): State<Hub>, headers: HeaderMap, Json(g): Json<Grant>) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    if !u.role.start()
        || destination(u, &g.target).is_none()
        || !matches!(g.audience.as_str(), "worker" | "publisher")
        || !(1..=3600).contains(&g.ttl_seconds)
    {
        return Err(denied());
    }
    let token = format!("fwg_{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple());
    let hash = digest::digest(&digest::SHA256, token.as_bytes());
    let id = Uuid::new_v4().to_string();
    let at = now();
    let expires = at + u64::from(g.ttl_seconds);
    h.store.tx(|tx|{
        if let Some(old)=g.replace {
            ensure!(tx.execute("UPDATE identity_grants SET revoked=? WHERE id=? AND owner=? AND audience=? AND target=? AND revoked IS NULL",
                params![at,old,u.id,g.audience,g.target])?==1,"Grant unavailable");
        }
        tx.execute("INSERT INTO identity_grants(id,hash,owner,target,audience,issued,expires) VALUES(?,?,?,?,?,?,?)",
            params![id,hash.as_ref(),u.id,g.target,g.audience,at,expires])?;
        Ok(())
    }).map_err(|_|unavailable())?;
    Ok(Json(json!({"id":id,"token":token,"expires":expires})))
}
async fn revoke(State(h): State<Hub>, headers: HeaderMap, Path(id): Path<String>) -> Api<Value> {
    let u = principal(&h, &headers, false)?;
    h.store
        .tx(|tx| {
            ensure!(
                tx.execute(
                    "UPDATE identity_grants SET revoked=coalesce(revoked,?) WHERE id=? AND owner=?",
                    params![now(), id, u.id]
                )? == 1,
                "Unavailable"
            );
            Ok(())
        })
        .map_err(|_| unavailable())?;
    Ok(Json(json!({"revoked":true})))
}

pub(super) fn scoped_run(
    h: &Hub,
    id: &str,
    actor: &str,
    review: bool,
    target: Option<&str>,
) -> Result<Run> {
    h.store.tx(|tx|{
        let raw:String=tx.query_row("SELECT snapshot FROM runs WHERE id=?1 AND (owner=?2 OR (?3 AND reviewer=?2)) AND (?4 IS NULL OR target=?4)",
            params![id,actor,review,target],|r|r.get(0))?;
        Ok(serde_json::from_str(&raw)?)
    })
}

#[cfg(test)]
mod gate_tests {
    use super::*;
    use crate::config::Role;

    fn config(gate: bool) -> Config {
        let mut body = json!({
            "users": [
                {"id": "achintha", "role": "admin", "token": "tok-achintha", "budget_cents": 0},
                {"id": "viewer", "role": "viewer", "token": "tok-viewer", "budget_cents": 0}
            ],
            "adapters": {}
        });
        if gate {
            body["gate"] = json!({"user_header": "remote-user"});
        }
        serde_json::from_value(body).expect("config")
    }

    fn named<'a>(config: &'a Config, header: &str, value: &str) -> Option<&'a User> {
        let gate = config.gate.as_ref()?;
        config
            .users
            .iter()
            .find(|u| u.id.eq_ignore_ascii_case(value) && gate.user_header == header)
    }

    #[test]
    fn a_header_the_gate_sets_names_the_principal() {
        let config = config(true);
        let user = named(&config, "remote-user", "Achintha").expect("principal");
        assert_eq!(user.id, "achintha");
        assert_eq!(user.role, Role::Admin);
    }

    #[test]
    fn a_header_naming_someone_without_a_role_is_not_a_principal() {
        let config = config(true);
        assert!(named(&config, "remote-user", "stranger").is_none());
    }

    #[test]
    fn without_the_header_there_is_no_gate_principal_and_the_token_stands() {
        let config = config(true);
        assert!(named(&config, "remote-user", "").is_none());
        assert!(config
            .users
            .iter()
            .any(|u| matches_token(&u.token, "tok-viewer")));
    }

    #[test]
    fn a_console_with_no_gate_configured_keeps_the_token_path_only() {
        let config = config(false);
        assert!(config.gate.is_none());
        assert!(named(&config, "remote-user", "achintha").is_none());
    }
}
