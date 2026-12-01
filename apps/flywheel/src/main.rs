mod config;
mod local;
mod memory;
mod outcomes;
mod resources;
mod server;
mod store;
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    server::start().await
}
