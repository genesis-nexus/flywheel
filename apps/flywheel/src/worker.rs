use anyhow::Result;
use flywheel_adapters::{adapter_timeout, Adapter, Registry};
use flywheel_engine::{AgentPhase, Job, Receipt};
use std::{future::Future, time::Duration};

/// A call that may outlive the 120-second lease has to renew it: every coding call, and an HTTP
/// adapter whose registry entry sets its own timeout.
fn renews(adapter: Option<&Adapter>) -> bool {
    adapter.and_then(adapter_timeout).is_some()
}

pub async fn execute<F, Beat, Report>(
    client: &reqwest::Client,
    registry: &Registry,
    job: &Job,
    renew: F,
    report: impl Fn(AgentPhase) -> Report,
) -> Result<Receipt>
where
    Report: Future<Output = ()>,
    F: Fn() -> Beat,
    Beat: Future<Output = Result<()>>,
{
    let work = flywheel_adapters::execute_with_progress(client, registry, job, report);
    if !renews(registry.get(&job.adapter)) {
        return work.await;
    }
    tokio::pin!(work);
    loop {
        tokio::select! {
            result = &mut work => return result,
            _ = tokio::time::sleep(Duration::from_secs(35)) => renew().await?,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_call_with_its_own_timeout_renews_its_lease() {
        let http = |timeout_seconds| Adapter::Http {
            endpoint: "http://127.0.0.1:7410/hermes-pr-review".into(),
            key_env: None,
            charge_cents: 10,
            timeout_seconds,
        };
        let coding = Adapter::HermesCoding {
            endpoint: "http://127.0.0.1:7410/hermes-coding".into(),
            key_env: None,
            charge_cents: 10,
            timeout_seconds: None,
        };
        assert!(renews(Some(&coding)));
        assert!(renews(Some(&http(Some(320)))));
        assert!(!renews(Some(&http(None))));
        assert!(!renews(Some(&Adapter::Demo)));
        assert!(!renews(None));
    }
}
