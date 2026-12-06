use anyhow::Result;
use flywheel_adapters::{Adapter, Registry};
use flywheel_engine::{AgentPhase, Job, Receipt};
use std::{future::Future, time::Duration};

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
    let adapter = registry.get(&job.adapter);
    if !matches!(adapter, Some(Adapter::HermesCoding { .. })) {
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
