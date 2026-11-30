mod config;
mod local;
mod outcomes;
mod server;
mod store;
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    server::start().await
}
