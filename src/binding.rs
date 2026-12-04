//! A native stdio definition; client-specific envelopes belong to the harness.
pub mod codex;

use anyhow::{Context, Result, ensure};
use serde::Serialize;
use std::path::Path;

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct McpBinding {
    pub command: String,
    pub args: Vec<String>,
}

fn text(path: &Path) -> Result<String> {
    let value = path
        .to_str()
        .context("MCP configuration needs UTF-8 paths")?;
    ensure!(
        !value.is_empty() && !value.contains('\0'),
        "invalid MCP executable or state path"
    );
    Ok(value.into())
}

impl McpBinding {
    /// Pure rendering: no native calls, profile reads, directory creation or secrets.
    pub fn new(executable: &Path, herdr: &Path, state: &Path) -> Result<Self> {
        ensure!(executable.is_absolute(), "MCP executable must be absolute");
        text(herdr)?;
        text(state)?;
        let herdr = if herdr.is_absolute() || herdr.components().count() == 1 {
            herdr.to_path_buf()
        } else {
            std::path::absolute(herdr)?
        };
        let native = text(&herdr)?;
        ensure!(
            !native.starts_with('-'),
            "use an absolute path for an executable name beginning with a dash"
        );
        Ok(Self {
            command: text(executable)?,
            args: vec![
                "--herdr-bin".into(),
                native,
                "--state-dir".into(),
                text(&std::path::absolute(state)?)?,
            ],
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn configuration_is_client_neutral_structured_and_preserves_special_characters() {
        let executable = Path::new("/installed tool/bin/heeler");
        let state = Path::new("/selected profile/quoted\"name");
        let binding = McpBinding::new(executable, Path::new("/native tools/herdr"), state).unwrap();
        assert_eq!(binding.command, executable.to_str().unwrap());
        assert_eq!(
            binding.args,
            [
                "--herdr-bin",
                "/native tools/herdr",
                "--state-dir",
                state.to_str().unwrap()
            ]
        );
        let value: serde_json::Value =
            serde_json::from_slice(&serde_json::to_vec(&binding).unwrap()).unwrap();
        assert_eq!(value["args"][3], state.to_str().unwrap());
        assert_eq!(value.as_object().unwrap().len(), 2);
    }

    #[test]
    fn state_and_relative_program_paths_are_bound_without_creating_them() {
        let directory = tempfile::tempdir().unwrap();
        let state = directory.path().join("missing");
        let binding = McpBinding::new(
            Path::new("/installed/heeler"),
            Path::new("./native/herdr"),
            &state,
        )
        .unwrap();
        assert!(Path::new(&binding.args[1]).is_absolute());
        assert!(!state.exists());
        assert!(McpBinding::new(Path::new("relative"), Path::new("herdr"), &state).is_err());
        assert!(McpBinding::new(Path::new("/installed/heeler"), Path::new(""), &state).is_err());
    }
}
