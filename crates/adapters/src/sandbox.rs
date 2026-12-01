//! Run one phase in a fresh guest. The trusted worker owns the model connection.
use anyhow::{ensure, Context, Result};
use std::{process::Stdio, time::Duration};
use tokio::{io::AsyncWriteExt, process::Command, time::timeout};

pub async fn transform(module: &str, digest: &str, phase: &str, input: &str) -> Result<String> {
    ensure!(input.len() <= 120_000, "Sandbox input exceeds limit");
    let node = std::env::var("FLYWHEEL_NODE").unwrap_or_else(|_| "node".into());
    let mut command = Command::new(node);
    command.env_clear();
    #[cfg(windows)]
    if let Some(root) = std::env::var_os("SystemRoot") {
        command.env("SystemRoot", root);
    }
    let mut child = command
        .args([
            "--max-old-space-size=32",
            "--wasm-max-mem-pages=32",
            "--wasm-max-table-size=1024",
            "--wasm-num-compilation-tasks=1",
            "--input-type=module",
            "-e",
            include_str!("../../../runtime/guest.mjs"),
            "--",
            module,
            digest,
            phase,
        ])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .kill_on_drop(true)
        .spawn()
        .context("Could not start the sandbox engine")?;
    let mut stdin = child.stdin.take().context("Sandbox input unavailable")?;
    let work = async move {
        stdin.write_all(input.as_bytes()).await?;
        drop(stdin);
        child.wait_with_output().await
    };
    let out = timeout(Duration::from_secs(3), work)
        .await
        .context("Sandbox deadline exceeded")??;
    ensure!(
        out.status.success(),
        "Sandbox rejected the module or its output"
    );
    Ok(String::from_utf8(out.stdout)?)
}
