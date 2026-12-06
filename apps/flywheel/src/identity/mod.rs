//! Hosted bearer verification at the boundary shared by both consoles.
use super::*;
use anyhow::{anyhow, ensure};
use axum::{extract::Request, middleware::Next};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD as B64, Engine};
use jsonwebtoken as jwt;
use ring::digest;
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
        // jsonwebtoken does not surface `crit`. Reject any critical-header token explicitly,
        // because this verifier understands no critical extensions.
        let raw = token.split('.').next().context("Invalid bearer")?;
        let raw: Value = serde_json::from_slice(&B64.decode(raw)?)?;
        ensure!(raw.get("crit").is_none(), "Invalid signature algorithm");
        let header = jwt::decode_header(token).map_err(|_| anyhow!("Invalid bearer"))?;
        ensure!(
            header.alg == jwt::Algorithm::EdDSA,
            "Invalid signature algorithm"
        );
        let key = self
            .keys
            .get(header.kid.as_deref().context("Missing key")?)
            .context("Unknown key")?;
        let mut rules = jwt::Validation::new(jwt::Algorithm::EdDSA);
        rules.leeway = 0;
        rules.validate_nbf = true;
        rules.set_issuer(&[&self.issuer]);
        rules.set_audience(&[&self.audience]);
        rules.set_required_spec_claims(&["exp", "iss", "aud"]);
        let claims = jwt::decode::<Claims>(
            token,
            &jwt::DecodingKey::from_ed_der(&B64.decode(key)?),
            &rules,
        )
        .map_err(|_| anyhow!("Invalid claims or signature"))?
        .claims;
        self.subjects
            .get(&claims.sub)
            .map(String::as_str)
            .context("Unknown subject")
    }
}

#[derive(Deserialize)]
struct Claims {
    sub: String,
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
        return Ok(api);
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
mod tests {
    use super::*;
    use ring::{
        rand::SystemRandom,
        signature::{Ed25519KeyPair, KeyPair},
    };

    fn keypair() -> Ed25519KeyPair {
        let doc = Ed25519KeyPair::generate_pkcs8(&SystemRandom::new()).unwrap();
        Ed25519KeyPair::from_pkcs8(doc.as_ref()).unwrap()
    }

    fn profile(pair: &Ed25519KeyPair) -> Profile {
        Profile {
            issuer: "https://issuer.test".into(),
            audience: "flywheel".into(),
            keys: BTreeMap::from([("k1".into(), B64.encode(pair.public_key().as_ref()))]),
            subjects: BTreeMap::from([("sub-1".into(), "owner-1".into())]),
        }
    }

    fn sign(pair: &Ed25519KeyPair, header: Value, claims: Value) -> String {
        let input = format!(
            "{}.{}",
            B64.encode(header.to_string()),
            B64.encode(claims.to_string())
        );
        let sig = pair.sign(input.as_bytes());
        format!("{input}.{}", B64.encode(sig.as_ref()))
    }

    fn header() -> Value {
        json!({"alg":"EdDSA","kid":"k1"})
    }

    fn claims() -> Value {
        json!({"iss":"https://issuer.test","aud":"flywheel","sub":"sub-1","exp":now()+300})
    }

    fn rejects(p: &Profile, token: &str) {
        assert!(p.owner(token).is_err(), "token should be rejected");
    }

    #[test]
    fn accepts_a_valid_token_and_maps_the_subject() {
        let pair = keypair();
        let p = profile(&pair);
        assert_eq!(
            p.owner(&sign(&pair, header(), claims())).unwrap(),
            "owner-1"
        );
    }

    #[test]
    fn accepts_audience_arrays_and_past_nbf() {
        let pair = keypair();
        let p = profile(&pair);
        let mut c = claims();
        c["aud"] = json!(["other", "flywheel"]);
        c["nbf"] = json!(now() - 10);
        assert_eq!(p.owner(&sign(&pair, header(), c)).unwrap(), "owner-1");
    }

    #[test]
    fn rejects_bad_headers() {
        let pair = keypair();
        let p = profile(&pair);
        rejects(
            &p,
            &sign(&pair, json!({"alg":"EdDSA","kid":"unknown"}), claims()),
        );
        rejects(&p, &sign(&pair, json!({"alg":"EdDSA"}), claims()));
        rejects(
            &p,
            &sign(&pair, json!({"alg":"HS256","kid":"k1"}), claims()),
        );
        rejects(&p, &sign(&pair, json!({"alg":"none","kid":"k1"}), claims()));
        rejects(
            &p,
            &sign(
                &pair,
                json!({"alg":"EdDSA","kid":"k1","crit":["exp"]}),
                claims(),
            ),
        );
    }

    #[test]
    fn rejects_bad_claims() {
        let pair = keypair();
        let p = profile(&pair);
        let bad = |key: &str, value: Value| {
            let mut c = claims();
            c[key] = value;
            sign(&pair, header(), c)
        };
        rejects(&p, &bad("iss", json!("https://evil.test")));
        rejects(&p, &bad("aud", json!("someone-else")));
        rejects(&p, &bad("aud", json!(["a", "b"])));
        rejects(&p, &bad("exp", json!(now() - 1)));
        rejects(&p, &bad("nbf", json!(now() + 3600)));
        rejects(&p, &bad("sub", json!("sub-unmapped")));
        for missing in ["iss", "aud", "exp", "sub"] {
            let mut c = claims();
            c.as_object_mut().unwrap().remove(missing);
            rejects(&p, &sign(&pair, header(), c));
        }
    }

    #[test]
    fn rejects_forged_malformed_and_oversized_tokens() {
        let pair = keypair();
        let p = profile(&pair);
        let other = keypair();
        rejects(&p, &sign(&other, header(), claims()));
        let good = sign(&pair, header(), claims());
        let (head, _) = good.rsplit_once('.').unwrap();
        rejects(&p, &format!("{head}.{}", B64.encode([0u8; 64])));
        rejects(&p, "");
        rejects(&p, "a.b");
        rejects(&p, "not.a.token");
        rejects(&p, &"a".repeat(16384));
    }
}
