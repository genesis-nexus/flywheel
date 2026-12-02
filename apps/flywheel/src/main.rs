mod config;
mod local;
mod outcomes;
mod resources;
mod server;
mod store;
mod worker;
#[tokio::main]
async fn main() -> anyhow::Result<()> {
    server::start().await
}
