//! Operator-configured adapters. Only a registry key appears in a workflow definition.
use anyhow::{anyhow, bail, ensure, Context, Result};
use flywheel_engine::{Artifact, Job, Receipt};
use reqwest::{Client, Url};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::BTreeMap, net::IpAddr, time::Duration};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum Adapter {
    Demo,
    Openai {
        endpoint: String,
        model: String,
        key_env: Option<String>,
        charge_cents: u32,
    },
    Http {
        endpoint: String,
        key_env: Option<String>,
        charge_cents: u32,
    },
}
impl Adapter {
    pub fn charge(&self) -> u32 {
        match self {
            Self::Demo => 0,
            Self::Openai { charge_cents, .. } | Self::Http { charge_cents, .. } => *charge_cents,
        }
    }
}
pub type Registry = BTreeMap<String, Adapter>;

pub fn endpoint(s: &str) -> Result<Url> {
    let url = Url::parse(s)?;
    let local = url.host_str().is_some_and(|h| {
        h == "localhost"
            || h.trim_matches(['[', ']'])
                .parse::<IpAddr>()
                .is_ok_and(|ip| ip.is_loopback())
    });
    ensure!(
        url.scheme() == "https" || (url.scheme() == "http" && local),
        "Use HTTPS or loopback HTTP"
    );
    ensure!(
        url.password().is_none()
            && url.username().is_empty()
            && url.query().is_none()
            && url.fragment().is_none(),
        "Use a credential-free endpoint"
    );
    Ok(url)
}
pub fn client() -> Result<Client> {
    Ok(Client::builder()
        .timeout(Duration::from_secs(75))
        .redirect(reqwest::redirect::Policy::none())
        .build()?)
}
fn demo(j: &Job) -> Artifact {
    let mut body=format!("Objective\n{}\n\nDeliverable\n{}\n\nEvidence\nThis local fixture processed the brief on attempt {}. Review the scope and verify the acceptance criteria before sign-off.",j.brief,j.instruction,j.attempt);
    if !j.feedback.is_empty() {
        body.push_str(&format!("\n\nRevision requested\n{}", j.feedback));
    }
    Artifact {
        label: format!("Review brief · attempt {}", j.attempt),
        body,
        url: None,
    }
}
pub async fn execute(client: &Client, registry: &Registry, j: &Job) -> Result<Receipt> {
    let adapter = registry
        .get(&j.adapter)
        .ok_or_else(|| anyhow!("Adapter is unavailable on this runner"))?;
    let charge = adapter.charge();
    ensure!(
        charge <= j.ceiling_cents,
        "Adapter charge exceeds reservation"
    );
    let artifact = match adapter {
        Adapter::Demo => demo(j),
        Adapter::Http {
            endpoint: address,
            key_env,
            ..
        }
        | Adapter::Openai {
            endpoint: address,
            key_env,
            ..
        } => {
            let (url, payload) = match adapter {
                Adapter::Openai { model, .. } => {
                    let path = format!("{}/chat/completions", address.trim_end_matches('/'));
                    let context = json!({"brief":j.brief,"previous_outcome":j.previous,"revision_feedback":j.feedback,"attempt":j.attempt});
                    (
                        endpoint(&path)?,
                        json!({"model":model,"messages":[{"role":"system","content":j.instruction},{"role":"user","content":context.to_string()}],"max_tokens":1200}),
                    )
                }
                _ => (
                    endpoint(address)?,
                    json!({"protocol":"flywheel.agent.v1","job":j}),
                ),
            };
            let mut request = client
                .post(url)
                .header("Idempotency-Key", &j.lease_id)
                .json(&payload);
            if let Some(name) = key_env {
                request = request
                    .bearer_auth(std::env::var(name).context("Adapter credential is missing")?);
            }
            let mut response = request
                .send()
                .await
                .map_err(|_| anyhow!("Adapter connection failed"))?;
            ensure!(
                response.status().is_success(),
                "Adapter returned HTTP {}",
                response.status().as_u16()
            );
            let mut bytes = Vec::new();
            while let Some(part) = response.chunk().await? {
                ensure!(
                    bytes.len() + part.len() <= 128_000,
                    "Adapter response exceeds size limit"
                );
                bytes.extend_from_slice(&part);
            }
            let value: Value =
                serde_json::from_slice(&bytes).context("Adapter returned invalid JSON")?;
            match adapter {
                Adapter::Openai { .. } => Artifact {
                    label: format!("Agent output · attempt {}", j.attempt),
                    body: value
                        .pointer("/choices/0/message/content")
                        .and_then(Value::as_str)
                        .context("Missing completion text")?
                        .into(),
                    url: None,
                },
                _ => serde_json::from_value(
                    value.get("artifact").cloned().context("Missing artifact")?,
                )?,
            }
        }
    };
    validate_artifact(&artifact)?;
    Ok(Receipt {
        artifact,
        cost_cents: charge,
    })
}
pub fn validate_artifact(a: &Artifact) -> Result<()> {
    ensure!(
        !a.body.trim().is_empty()
            && a.body.len() <= 32000
            && !a.label.trim().is_empty()
            && a.label.len() <= 200,
        "Invalid artifact content"
    );
    if let Some(link) = &a.url {
        let url = Url::parse(link)?;
        if url.scheme() != "https"
            || url.host().is_none()
            || !url.username().is_empty()
            || url.password().is_some()
        {
            bail!("Artifact link must use HTTPS");
        }
    }
    Ok(())
}
