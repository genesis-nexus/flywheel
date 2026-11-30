mod config;
mod local;
mod server;
mod store;
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    server::start().await
}
