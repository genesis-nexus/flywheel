use anyhow::{ensure, Context, Result};
use flywheel_adapters::{endpoint, validate_adapter_timeout, Adapter, Registry};
use serde::{Deserialize, Serialize};
use std::{collections::BTreeSet, env, fs};
use subtle::ConstantTimeEq;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    Admin,
    Editor,
    Reviewer,
    Viewer,
}
impl Role {
    pub fn start(self) -> bool {
        matches!(self, Self::Admin | Self::Editor)
    }
    pub fn review(self) -> bool {
        !matches!(self, Self::Viewer)
    }
}
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct User {
    pub id: String,
    pub role: Role,
    pub token: String,
    #[serde(default)]
    pub read_owners: Vec<String>,
    pub worker_token: Option<String>,
    pub central_token: Option<String>,
    pub cloud_token: Option<String>,
    pub budget_cents: u32,
    #[serde(default = "default_active_steps")]
    pub max_active_steps: u32,
}
fn default_active_steps() -> u32 {
    4
}
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    pub users: Vec<User>,
    pub adapters: std::collections::BTreeMap<String, CatalogEntry>,
    /// The header the authenticating proxy in front of the console sets, if there is one.
    #[serde(default)]
    pub gate: Option<Gate>,
}

/// Where the console learns who is signed in, when a proxy sits in front of it.
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Gate {
    /// The header carrying the signed-in person's name, for example "remote-user".
    pub user_header: String,
}
#[derive(Clone, Deserialize)]
#[serde(untagged)]
pub enum CatalogEntry {
    Legacy(Adapter),
    Price(Price),
}
#[derive(Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Price {
    charge_cents: u32,
}
impl CatalogEntry {
    pub fn charge(&self) -> u32 {
        match self {
            Self::Price(p) => p.charge_cents,
            Self::Legacy(a) => a.charge(),
        }
    }
}
pub fn matches_token(secret: &str, token: &str) -> bool {
    bool::from(secret.as_bytes().ct_eq(token.as_bytes()))
}
pub fn registry_valid(reg: &Registry) -> Result<()> {
    for (id, a) in reg {
        ensure!(!id.trim().is_empty(), "Empty adapter name");
        validate_adapter_timeout(a)?;
        if id == "hermes-coding" {
            ensure!(
                matches!(a, Adapter::HermesCoding { .. }),
                "Register the Hermes coding runtime with its verifier"
            );
        }
        match a {
            Adapter::Demo => {}
            Adapter::Sandbox {
                endpoint: e,
                module,
                sha256,
                ..
            } => {
                endpoint(e)?;
                ensure!(
                    !module.is_empty()
                        && sha256.len() == 64
                        && sha256.bytes().all(|v| v.is_ascii_hexdigit()),
                    "Configure a pinned sandbox module"
                );
            }
            Adapter::HermesCoding {
                endpoint: e,
                key_env,
                ..
            } => {
                ensure!(key_env.is_some(), "Coding adapter requires a credential");
                endpoint(e)?;
            }
            Adapter::Http { endpoint: e, .. } | Adapter::Openai { endpoint: e, .. } => {
                endpoint(e)?;
            }
        }
    }
    Ok(())
}
impl Config {
    pub fn load() -> Result<Self> {
        let p = env::var("FLYWHEEL_CONFIG")
            .context("Set FLYWHEEL_CONFIG or start with python3 scripts/dev.py")?;
        let c: Self = serde_json::from_slice(&fs::read(p)?)?;
        let mut ids = BTreeSet::new();
        let mut tokens = BTreeSet::new();
        ensure!(!c.users.is_empty(), "Configure at least one user");
        for u in &c.users {
            ensure!(
                !u.id.is_empty()
                    && u.id.len() <= 64
                    && u.id
                        .chars()
                        .all(|v| v.is_ascii_alphanumeric() || matches!(v, '-' | '_'))
                    && ids.insert(&u.id),
                "Invalid or duplicate user ID"
            );
            for t in std::iter::once(&u.token)
                .chain(u.worker_token.iter())
                .chain(u.cloud_token.iter())
                .chain(u.central_token.iter())
            {
                ensure!(
                    t.len() >= 24 && tokens.insert(t),
                    "Use unique credentials of at least 24 characters"
                );
            }
        }
        ensure!(
            c.users
                .iter()
                .flat_map(|u| &u.read_owners)
                .all(|owner| ids.contains(owner)),
            "Read grants must name a configured user"
        );
        ensure!(
            c.adapters.keys().all(|k| !k.trim().is_empty()),
            "Empty adapter name"
        );
        Ok(c)
    }
}
