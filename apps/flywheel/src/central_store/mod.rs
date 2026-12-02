//! The bridge holds the PostgreSQL row lock until the SQLite transaction closes.
//! A disconnected parent rolls back. The hub never opens its local DB in shared mode.
use anyhow::{ensure, Context, Result};
use rusqlite::Connection;
use std::io::{BufRead, BufReader, Write};
use std::process::{Command, Stdio};

pub(super) fn transaction<T>(f: impl FnOnce(&mut Connection) -> Result<T>) -> Result<T> {
    let mut child = Command::new(
        std::env::var_os("FLYWHEEL_ORCHESTRATION_PYTHON").unwrap_or_else(|| "python3".into()),
    )
    .args(["-c", include_str!("../../../../db/shared.py"), "bridge"])
    .stdin(Stdio::piped())
    .stdout(Stdio::piped())
    .spawn()?;
    let mut input = child.stdin.take().context("Missing transaction input")?;
    let mut output = BufReader::new(child.stdout.take().context("Missing transaction output")?);
    let result = (|| {
        let mut path = String::new();
        output.read_line(&mut path)?;
        ensure!(!path.trim().is_empty(), "Shared database unavailable");
        let value = {
            let mut conn = Connection::open_with_flags(
                path.trim_end(),
                rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE,
            )?;
            let value = f(&mut conn)?;
            conn.close().map_err(|(_, err)| err)?;
            value
        };
        input.write_all(b"commit\n")?;
        let mut ack = String::new();
        output.read_line(&mut ack)?;
        ensure!(
            ack.trim_end() == "committed",
            "Shared commit requires reconciliation"
        );
        Ok(value)
    })();
    drop(input);
    let status = child.wait()?;
    let value = result?;
    ensure!(status.success(), "Shared database unavailable");
    Ok(value)
}
