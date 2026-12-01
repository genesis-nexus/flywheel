//! Opt-in Flywheel native supervisor transport. The text adapter registry is independent.
use anyhow::{bail, ensure, Context, Result};
use serde_json::{json, Value};
use std::{future::Future, path::PathBuf, process::Stdio, time::Duration};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::Command,
};

const VERSION: &str = "flywheel.build.v1";

pub trait Transport {
    fn exchange(&self, request: &Value) -> impl Future<Output = Result<Vec<Value>>> + Send;
}

/// Paths are supplied by the operator. The grant is private to the hub and the supervisor.
pub struct LocalSupervisor {
    pub python: PathBuf,
    pub supervisor: PathBuf,
    pub config: PathBuf,
    pub grant: PathBuf,
}

impl Transport for LocalSupervisor {
    async fn exchange(&self, request: &Value) -> Result<Vec<Value>> {
        let bytes = serde_json::to_vec(request)?;
        ensure!(bytes.len() <= 65536, "Build frame exceeds limit");
        let mut child = Command::new(&self.python)
            .args(["-E", "-s"])
            .arg(&self.supervisor)
            .arg("--config")
            .arg(&self.config)
            .arg("--grant")
            .arg(&self.grant)
            .arg("exchange")
            .env_clear()
            .env("PATH", "/usr/local/bin:/usr/bin:/bin")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()?;
        tokio::time::timeout(Duration::from_secs(45), async {
            let mut input = child.stdin.take().context("Missing supervisor stdin")?;
            input.write_all(&bytes).await?;
            drop(input);
            let mut output = Vec::new();
            child
                .stdout
                .take()
                .context("Missing supervisor stdout")?
                .take(1_048_577)
                .read_to_end(&mut output)
                .await?;
            ensure!(output.len() <= 1_048_576, "Supervisor reply exceeds limit");
            ensure!(
                child.wait().await?.success(),
                "Native supervisor unavailable or refused request"
            );
            Ok(serde_json::from_slice(&output)?)
        })
        .await
        .context("Native supervisor timeout")?
    }
}

pub struct NativeBackend<T>(pub T);

impl<T: Transport> NativeBackend<T> {
    async fn exchange(&self, frame: &Value) -> Result<Vec<Value>> {
        let messages = self.0.exchange(frame).await?;
        ensure!(
            !messages.is_empty()
                && messages
                    .iter()
                    .all(|m| m["protocol"] == VERSION && m["identity"] == frame["identity"]),
            "Mismatched supervisor reply"
        );
        Ok(messages)
    }

    /// After an ambiguous send, lookup is the only automatic action.
    pub async fn submit(&self, frame: &Value) -> Result<Vec<Value>> {
        ensure!(
            frame["protocol"] == VERSION
                && frame["kind"] == "submit"
                && frame["identity"]["backend_id"] == "pilot-native",
            "Unsupported build submission"
        );
        let messages = match self.0.exchange(frame).await {
            Ok(messages) => messages,
            Err(_) => return self.lookup(&frame["identity"], 0).await,
        };
        ensure!(
            messages.len() == 1
                && messages[0]["protocol"] == VERSION
                && messages[0]["identity"] == frame["identity"]
                && matches!(messages[0]["kind"].as_str(), Some("accepted" | "response")),
            "Invalid submit receipt"
        );
        Ok(messages)
    }

    pub async fn lookup(&self, identity: &Value, after_seq: u64) -> Result<Vec<Value>> {
        let frame =
            json!({"protocol":VERSION,"kind":"lookup","identity":identity,"after_seq":after_seq});
        let messages = self.exchange(&frame).await?;
        if messages.len() == 1 && messages[0]["kind"] == "response" {
            return Ok(messages);
        }
        let header = &messages[0];
        ensure!(header["kind"] == "lookup_result", "Expected lookup result");
        let mut cursor = after_seq;
        for event in &messages[1..] {
            cursor = cursor.checked_add(1).context("Invalid cursor")?;
            ensure!(event["seq"].as_u64() == Some(cursor), "Build replay gap");
        }
        ensure!(
            header["last_seq"].as_u64() == Some(cursor),
            "Incomplete build replay"
        );
        Ok(messages)
    }

    pub async fn cancel(&self, identity: &Value, reason: &str) -> Result<Value> {
        let frame = json!({"protocol":VERSION,"kind":"cancel","identity":identity,"reason":reason});
        let mut reply = self.exchange(&frame).await?;
        if reply.len() != 1
            || !matches!(
                reply[0]["kind"].as_str(),
                Some("cancel_ack" | "lookup_result" | "response")
            )
        {
            bail!("Invalid cancellation receipt");
        }
        Ok(reply.remove(0))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::Mutex;

    #[derive(Default)]
    struct FakeTransport {
        sent: Mutex<Vec<String>>,
        offline: bool,
        gap: bool,
    }

    impl Transport for FakeTransport {
        async fn exchange(&self, request: &Value) -> Result<Vec<Value>> {
            let kind = request["kind"].as_str().unwrap();
            self.sent.lock().unwrap().push(kind.to_owned());
            if self.offline || kind == "submit" {
                bail!("Lost response");
            }
            let id = &request["identity"];
            let response = match kind {
                "lookup" => json!({"protocol":VERSION,"kind":"lookup_result","identity":id,
                                    "attempt":1,"last_seq":if self.gap {1} else {0}}),
                "cancel" => json!({"protocol":VERSION,"kind":"cancel_ack","identity":id,
                                    "attempt":1,"seq":1,"disposition":"stopping"}),
                _ => bail!("Unexpected request"),
            };
            Ok(vec![response])
        }
    }

    fn submit() -> Value {
        let trace: Vec<Value> = serde_json::from_str(include_str!(
            "../../../../contracts/build-v1/examples/retry-exchange.json"
        ))
        .unwrap();
        trace[0].clone()
    }

    #[tokio::test]
    async fn lost_ack_looks_up_one_assignment_and_propagates_cancel() -> Result<()> {
        let backend = NativeBackend(FakeTransport::default());
        let request = submit();
        assert_eq!(backend.submit(&request).await?[0]["kind"], "lookup_result");
        assert_eq!(
            backend.cancel(&request["identity"], "Stop").await?["kind"],
            "cancel_ack"
        );
        assert_eq!(
            *backend.0.sent.lock().unwrap(),
            ["submit", "lookup", "cancel"]
        );
        Ok(())
    }

    #[tokio::test]
    async fn outage_and_incomplete_replay_do_not_resubmit() {
        for (offline, gap) in [(true, false), (false, true)] {
            let backend = NativeBackend(FakeTransport {
                offline,
                gap,
                ..Default::default()
            });
            assert!(backend.submit(&submit()).await.is_err());
            assert_eq!(*backend.0.sent.lock().unwrap(), ["submit", "lookup"]);
        }
    }
}
