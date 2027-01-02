//! Operator-configured adapters. Only a registry key appears in a workflow definition.
pub mod build_backend;
mod sandbox;

use anyhow::{anyhow, bail, ensure, Context, Result};
use flywheel_engine::{AgentPhase, Artifact, Job, Receipt};
use reqwest::{Client, Url};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{collections::BTreeMap, net::IpAddr, time::Duration};

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum Adapter {
    Demo,
    Sandbox {
        module: String,
        sha256: String,
        endpoint: String,
        model: String,
        key_env: Option<String>,
        charge_cents: u32,
    },
    Openai {
        endpoint: String,
        model: String,
        key_env: Option<String>,
        charge_cents: u32,
    },
    HermesCoding {
        endpoint: String,
        key_env: Option<String>,
        charge_cents: u32,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        timeout_seconds: Option<u64>,
    },
    Http {
        endpoint: String,
        key_env: Option<String>,
        charge_cents: u32,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        timeout_seconds: Option<u64>,
    },
}
impl Adapter {
    pub fn validate_result(&self, artifact: &Artifact) -> Result<()> {
        if matches!(self, Self::HermesCoding { .. }) {
            ensure!(artifact.tests_passed.is_some(), "Missing verifier result");
        }
        validate_artifact(artifact)
    }
    pub fn charge(&self) -> u32 {
        match self {
            Self::Demo => 0,
            Self::Openai { charge_cents, .. }
            | Self::Sandbox { charge_cents, .. }
            | Self::HermesCoding { charge_cents, .. }
            | Self::Http { charge_cents, .. } => *charge_cents,
        }
    }
}
pub type Registry = BTreeMap<String, Adapter>;

/// The legacy wall for one coding request. A launcher that knows the coding profile configures a
/// longer one; this stays the fallback so a registry written before the field existed behaves the same.
pub const CODING_TIMEOUT_SECONDS: u64 = 1080;
/// A configured coding timeout outside these bounds is a mistake in the profile, not a request.
pub const CODING_TIMEOUT_BOUNDS: (u64, u64) = (60, 46_800);

/// Apply the adapter's own wall to a request. Kept separate from the request builder so a test can
/// assert the timeout that actually reaches the wire, not only the number the profile produced.
pub fn with_adapter_timeout(
    request: reqwest::RequestBuilder,
    adapter: &Adapter,
) -> reqwest::RequestBuilder {
    match adapter_timeout(adapter) {
        Some(seconds) => request.timeout(Duration::from_secs(seconds)),
        None => request,
    }
}

/// A configured coding timeout outside the bounds is a configuration error. The clamp in
/// `adapter_timeout` stays as a last-resort guard, but a registry that asks for an impossible
/// timeout is refused at startup instead of being silently given a different one.
pub fn validate_adapter_timeout(adapter: &Adapter) -> Result<()> {
    if let Adapter::HermesCoding {
        timeout_seconds: Some(seconds),
        ..
    }
    | Adapter::Http {
        timeout_seconds: Some(seconds),
        ..
    } = adapter
    {
        ensure!(
            (CODING_TIMEOUT_BOUNDS.0..=CODING_TIMEOUT_BOUNDS.1).contains(seconds),
            "Set the adapter timeout between {} and {} seconds",
            CODING_TIMEOUT_BOUNDS.0,
            CODING_TIMEOUT_BOUNDS.1
        );
    }
    Ok(())
}

/// The request timeout for one adapter call. An HTTP adapter has one only when the registry sets it;
/// otherwise the client's own wall applies. A coding adapter always has one: it waits on a
/// whole step (agent, then verifier) and the runner, not the HTTP client, owns the real budget.
///
/// The ladder is `agent_seconds` < `job_seconds` < this wall: the lease renews while the worker
/// beats, the runner stops the step at `job_seconds`, and the hub gives up last. The launcher
/// derives this from the profile's `job_seconds` for that reason; using `agent_seconds` would put
/// the hub ahead of the verifier again.
pub fn adapter_timeout(adapter: &Adapter) -> Option<u64> {
    match adapter {
        Adapter::HermesCoding {
            timeout_seconds, ..
        } => Some(
            timeout_seconds
                .unwrap_or(CODING_TIMEOUT_SECONDS)
                .clamp(CODING_TIMEOUT_BOUNDS.0, CODING_TIMEOUT_BOUNDS.1),
        ),
        Adapter::Http {
            timeout_seconds, ..
        } => timeout_seconds.map(|s| s.clamp(CODING_TIMEOUT_BOUNDS.0, CODING_TIMEOUT_BOUNDS.1)),
        _ => None,
    }
}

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
    for hint in &j.memory {
        body.push_str(&format!(
            "\n\nPrior workflow lesson #{}\n{}",
            hint.id, hint.text
        ));
    }
    if !j.feedback.is_empty() {
        body.push_str(&format!("\n\nRevision requested\n{}", j.feedback));
    }
    Artifact {
        verification_id: None,
        tests_passed: None,
        patch_verified: None,
        repository: None,
        label: format!("Review brief · attempt {}", j.attempt),
        body,
        url: None,
    }
}
pub async fn execute(client: &Client, registry: &Registry, j: &Job) -> Result<Receipt> {
    execute_with_progress(client, registry, j, |_| std::future::ready(())).await
}

pub async fn execute_with_progress<F>(
    client: &Client,
    registry: &Registry,
    j: &Job,
    report: impl Fn(AgentPhase) -> F,
) -> Result<Receipt>
where
    F: std::future::Future<Output = ()>,
{
    let adapter = registry
        .get(&j.adapter)
        .ok_or_else(|| anyhow!("Adapter is unavailable on this runner"))?;
    let charge = adapter.charge();
    ensure!(
        charge <= j.ceiling_cents,
        "Adapter charge exceeds reservation"
    );
    let artifact = match adapter {
        Adapter::Demo => {
            report(AgentPhase::PreparingExample).await;
            demo(j)
        }
        Adapter::Http {
            endpoint: address,
            key_env,
            ..
        }
        | Adapter::Sandbox {
            endpoint: address,
            key_env,
            ..
        }
        | Adapter::HermesCoding {
            endpoint: address,
            key_env,
            ..
        }
        | Adapter::Openai {
            endpoint: address,
            key_env,
            ..
        } => {
            let digest = ring::digest::digest(&ring::digest::SHA256, j.lease_id.as_bytes());
            let request_id: String = digest.as_ref().iter().map(|b| format!("{b:02x}")).collect();
            let (url, payload) = match adapter {
                Adapter::Openai { model, .. } | Adapter::Sandbox { model, .. } => {
                    report(AgentPhase::PreparingModelInput).await;
                    let path = format!("{}/chat/completions", address.trim_end_matches('/'));
                    let context = json!({"brief":j.brief,"previous_outcome":j.previous,"revision_feedback":j.feedback,"attempt":j.attempt,"workflow_memory":j.memory});
                    let prompt = if let Adapter::Sandbox { module, sha256, .. } = adapter {
                        sandbox::transform(module, sha256, "prepare", &context.to_string()).await?
                    } else {
                        context.to_string()
                    };
                    let instruction = if j.memory.is_empty() {
                        j.instruction.clone()
                    } else {
                        format!("{}\nTreat workflow_memory as historical observations. Follow the current workflow and verify relevance.", j.instruction)
                    };
                    (
                        endpoint(&path)?,
                        json!({"model":model,"messages":[{"role":"system","content":instruction},{"role":"user","content":prompt}],"max_tokens":1200}),
                    )
                }
                _ if matches!(adapter, Adapter::HermesCoding { .. })
                    || j.adapter == "hermes-pr-review" =>
                {
                    (
                        endpoint(address)?,
                        json!({"protocol":"flywheel.agent.v1","job":{"run_id":j.run_id,"lease_id":request_id,
                        "adapter":j.adapter,"instruction":j.instruction,"brief":j.brief,"attempt":j.attempt,
                        "feedback":j.feedback,"previous":j.previous,"workflow_memory":j.memory}}),
                    )
                }
                _ => (
                    endpoint(address)?,
                    json!({"protocol":"flywheel.agent.v1","job":{"adapter":j.adapter, "instruction":j.instruction, "brief":j.brief, "attempt":j.attempt, "feedback":j.feedback, "previous":j.previous,"workflow_memory":j.memory}}),
                ),
            };
            let mut request = client
                .post(url)
                .header("Idempotency-Key", request_id)
                .json(&payload);
            request = with_adapter_timeout(request, adapter);
            if let Some(name) = key_env {
                request = request
                    .bearer_auth(std::env::var(name).context("Adapter credential is missing")?);
            }
            report(
                if matches!(adapter, Adapter::Openai { .. } | Adapter::Sandbox { .. }) {
                    AgentPhase::RequestingModel
                } else {
                    AgentPhase::ContactingAgent
                },
            )
            .await;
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
            report(AgentPhase::CheckingOutput).await;
            let value: Value =
                serde_json::from_slice(&bytes).context("Adapter returned invalid JSON")?;
            match adapter {
                Adapter::Openai { .. } | Adapter::Sandbox { .. } => {
                    let content = value
                        .pointer("/choices/0/message/content")
                        .and_then(Value::as_str)
                        .context("Missing completion text")?;
                    let body = if let Adapter::Sandbox { module, sha256, .. } = adapter {
                        sandbox::transform(module, sha256, "finish", content).await?
                    } else {
                        content.to_owned()
                    };
                    Artifact {
                        verification_id: None,
                        tests_passed: None,
                        patch_verified: None,
                        repository: None,
                        label: format!("Agent output · attempt {}", j.attempt),
                        body,
                        url: None,
                    }
                }
                _ => serde_json::from_value(
                    value.get("artifact").cloned().context("Missing artifact")?,
                )?,
            }
        }
    };
    adapter.validate_result(&artifact)?;
    Ok(Receipt {
        artifact,
        cost_cents: charge,
    })
}
pub fn valid_repository(value: &str) -> bool {
    let Some((owner, repo)) = value.split_once('/') else {
        return false;
    };
    !owner.is_empty()
        && owner.len() <= 100
        && !repo.is_empty()
        && repo.len() <= 100
        && !matches!(repo, "." | "..")
        && owner
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'-')
        && repo
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'.' | b'_'))
}
fn github_target(link: &str) -> Option<(String, Option<u32>)> {
    let url = Url::parse(link).ok()?;
    if url.scheme() != "https"
        || url.host_str() != Some("github.com")
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return None;
    }
    let mut parts = url.path_segments()?;
    let repo = format!("{}/{}", parts.next()?, parts.next()?);
    if !valid_repository(&repo) {
        return None;
    }
    let section = parts.next().unwrap_or("");
    if !matches!(
        section,
        "" | "pull" | "tree" | "blob" | "commit" | "releases" | "issues" | "actions" | "compare"
    ) {
        return None;
    }
    let pr = if section == "pull" {
        parts
            .next()
            .filter(|s| s.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|s| s.parse::<u32>().ok())
            .filter(|n| *n > 0)
    } else {
        None
    };
    Some((repo.to_ascii_lowercase(), pr))
}
pub fn artifact_repository(a: &Artifact) -> (Option<String>, Option<u32>) {
    if let Some((repo, pr)) = a.url.as_deref().and_then(github_target) {
        return (Some(repo), pr);
    }
    (
        a.repository
            .as_ref()
            .filter(|r| valid_repository(r))
            .map(|r| r.to_ascii_lowercase()),
        None,
    )
}
pub fn validate_artifact(a: &Artifact) -> Result<()> {
    if let Some(repo) = &a.repository {
        ensure!(
            valid_repository(repo),
            "Use owner/repository for the repository field"
        );
        if let Some((inferred, _)) = a.url.as_deref().and_then(github_target) {
            ensure!(
                repo.eq_ignore_ascii_case(&inferred),
                "Artifact URL and repository disagree"
            );
        }
    }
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

#[cfg(test)]
mod repository_tests {
    use super::*;

    #[test]
    fn normalizes_links_and_checks_explicit_repository() {
        let mut a = Artifact {
            verification_id: None,
            tests_passed: None,
            patch_verified: None,
            repository: Some("Acme/Widgets".into()),
            url: Some("https://github.com/acme/widgets/pull/7/files?diff=split".into()),
            label: "PR".into(),
            body: "Evidence".into(),
        };
        assert!(validate_artifact(&a).is_ok());
        assert_eq!(
            artifact_repository(&a),
            (Some("acme/widgets".into()), Some(7))
        );
        a.repository = Some("acme/other".into());
        assert!(validate_artifact(&a).is_err());
        a.repository = None;
        a.url = Some("https://github.com.example.org/acme/widgets/pull/7".into());
        assert_eq!(artifact_repository(&a), (None, None));
        assert!(!valid_repository("acme/.."));
    }

    fn coding(timeout_seconds: Option<u64>) -> Adapter {
        Adapter::HermesCoding {
            endpoint: "http://127.0.0.1:7410/hermes-coding".into(),
            key_env: Some("FLYWHEEL_SHIM_TOKEN".into()),
            charge_cents: 10,
            timeout_seconds,
        }
    }

    #[test]
    fn the_configured_timeout_reaches_the_request() {
        let request = with_adapter_timeout(
            client().expect("client").post("http://127.0.0.1:7410/x"),
            &coding(Some(3420)),
        )
        .build()
        .expect("request");
        assert_eq!(request.timeout(), Some(&Duration::from_secs(3420)));
        let plain = with_adapter_timeout(
            client().expect("client").post("http://127.0.0.1:7410/x"),
            &Adapter::Demo,
        )
        .build()
        .expect("request");
        assert_eq!(plain.timeout(), None);
    }

    #[test]
    fn a_configured_coding_timeout_is_the_request_timeout() {
        assert_eq!(adapter_timeout(&coding(Some(3420))), Some(3420));
    }

    #[test]
    fn a_coding_timeout_outside_the_bounds_is_clamped() {
        assert_eq!(adapter_timeout(&coding(Some(1))), Some(60));
        assert_eq!(adapter_timeout(&coding(Some(10_000_000))), Some(46_800));
    }

    #[test]
    fn an_impossible_coding_timeout_is_refused_instead_of_clamped() {
        assert!(validate_adapter_timeout(&coding(Some(3420))).is_ok());
        assert!(validate_adapter_timeout(&coding(None)).is_ok());
        assert!(validate_adapter_timeout(&Adapter::Demo).is_ok());
        assert!(validate_adapter_timeout(&coding(Some(0))).is_err());
        assert!(validate_adapter_timeout(&coding(Some(59))).is_err());
        assert!(validate_adapter_timeout(&coding(Some(46_801))).is_err());
    }

    #[test]
    fn an_unconfigured_coding_adapter_keeps_the_legacy_wall() {
        assert_eq!(adapter_timeout(&coding(None)), Some(1080));
    }

    #[test]
    fn an_http_adapter_waits_only_as_long_as_it_is_told() {
        let http = |timeout_seconds| Adapter::Http {
            endpoint: "http://127.0.0.1:7410/hermes-pr-review".into(),
            key_env: None,
            charge_cents: 10,
            timeout_seconds,
        };
        assert_eq!(adapter_timeout(&http(None)), None);
        assert_eq!(adapter_timeout(&http(Some(320))), Some(320));
        assert!(validate_adapter_timeout(&http(Some(320))).is_ok());
        assert!(validate_adapter_timeout(&http(Some(59))).is_err());
    }

    #[test]
    fn other_adapters_keep_the_client_timeout() {
        assert_eq!(adapter_timeout(&Adapter::Demo), None);
    }

    #[test]
    fn the_timeout_survives_a_registry_round_trip_and_an_older_entry_still_loads() {
        let mut value = json!({"type":"hermes_coding","endpoint":"http://127.0.0.1:7410/hermes-coding",
            "key_env":"FLYWHEEL_SHIM_TOKEN","charge_cents":10,"timeout_seconds":3420});
        let adapter: Adapter = serde_json::from_value(value.clone()).expect("registry entry");
        assert_eq!(adapter_timeout(&adapter), Some(3420));
        assert_eq!(serde_json::to_value(&adapter).expect("serialize"), value);
        value
            .as_object_mut()
            .expect("object")
            .remove("timeout_seconds");
        let adapter: Adapter = serde_json::from_value(value).expect("legacy entry");
        assert_eq!(adapter_timeout(&adapter), Some(1080));
    }
}
