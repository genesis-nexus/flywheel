mod config;
mod local;
mod memory;
mod outcomes;
mod resources;
mod server;
pub mod store;
mod worker;
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    server::start().await
}
