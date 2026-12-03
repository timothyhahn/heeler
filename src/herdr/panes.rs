use super::Herdr;
use crate::model::{validate_pane_id, validate_session};
use anyhow::{Result, ensure};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::time::Duration;

/// A terminal identity, including shells where an agent failed to register.
#[derive(Debug, Clone, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PaneTarget {
    pub session: String,
    pub pane_id: String,
    pub terminal_id: String,
}

impl PaneTarget {
    fn validate(&self) -> Result<()> {
        validate_session(&self.session)?;
        validate_pane_id(&self.pane_id)?;
        ensure!(
            !self.terminal_id.is_empty()
                && self.terminal_id.len() <= 128
                && !self.terminal_id.chars().any(char::is_control),
            "invalid terminal ID"
        );
        Ok(())
    }
}

impl Herdr {
    pub async fn pane_process_info(&self, target: &PaneTarget) -> Result<serde_json::Value> {
        target.validate()?;
        self.check_pane(target).await?;
        let value = self
            .session_json(
                &target.session,
                vec![
                    "pane".into(),
                    "process-info".into(),
                    "--pane".into(),
                    target.pane_id.clone(),
                ],
                Duration::from_secs(5),
                false,
            )
            .await?;
        self.check_pane(target).await?;
        Ok(value)
    }

    async fn check_pane(&self, target: &PaneTarget) -> Result<()> {
        let snapshot = self.snapshot(&target.session).await?;
        ensure!(
            snapshot
                .panes
                .iter()
                .filter(
                    |pane| pane.pane_id == target.pane_id && pane.terminal_id == target.terminal_id
                )
                .count()
                == 1,
            "pane location or terminal identity changed; inspect before reading"
        );
        Ok(())
    }

    pub async fn read_pane(&self, target: &PaneTarget, lines: u32) -> Result<String> {
        target.validate()?;
        ensure!((1..=500).contains(&lines), "read lines must be 1–500");
        self.check_pane(target).await?;
        let args = Self::session_args(
            &target.session,
            vec![
                "pane".into(),
                "read".into(),
                target.pane_id.clone(),
                "--source".into(),
                "visible".into(),
                "--lines".into(),
                lines.to_string(),
                "--format".into(),
                "text".into(),
            ],
        )?;
        let text = self.run(&args, Duration::from_secs(5)).await?;
        // Do not expose a replacement terminal's output after an alias race.
        self.check_pane(target).await?;
        Ok(text)
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;

    fn target() -> PaneTarget {
        PaneTarget {
            session: "work.test".into(),
            pane_id: "w1:p1".into(),
            terminal_id: "owned-terminal".into(),
        }
    }

    fn fixture(replace: bool, refuse: bool) -> (tempfile::TempDir, Herdr) {
        let root = tempfile::tempdir().unwrap();
        let native = root.path().join("herdr");
        let mut snapshot: serde_json::Value = serde_json::from_str(include_str!(
            "../../tests/fixtures/herdr-0.9.5-snapshot.json"
        ))
        .unwrap();
        snapshot["result"]["snapshot"]["agents"] = json!([]);
        snapshot["result"]["snapshot"]["panes"][0]["terminal_id"] = json!("owned-terminal");
        let first = serde_json::to_string(&snapshot).unwrap();
        if replace {
            snapshot["result"]["snapshot"]["panes"][0]["terminal_id"] = json!("replacement");
        }
        let later = serde_json::to_string(&snapshot).unwrap();
        fs::write(root.path().join("before"), first).unwrap();
        fs::write(root.path().join("after"), later).unwrap();
        fs::write(
            root.path().join("process"),
            br#"{"result":{"pid":123,"foreground":"codex"}}"#,
        )
        .unwrap();
        fs::write(&native, format!("#!/bin/sh\ncd '{}' || exit 1\nprintf '%s\\n' \"$*\" >> calls\ncase \"$*\" in\n'--session=work.test api snapshot') if test -f read; then cat after; else cat before; fi;;\n'--session=work.test pane read w1:p1 --source visible --lines 40 --format text') touch read; {}; printf '%s' 'startup diagnostic';;\n'--session=work.test pane process-info --pane w1:p1') cat process;;\n*) exit 2;;\nesac\n", root.path().display(), if refuse { "exit 1" } else { ":" })).unwrap();
        fs::set_permissions(&native, fs::Permissions::from_mode(0o700)).unwrap();
        (root, Herdr::new(native))
    }

    #[tokio::test]
    async fn reads_owned_shell_without_fabricating_an_agent_or_mutating_it() {
        let (root, herdr) = fixture(false, false);
        assert_eq!(
            herdr.read_pane(&target(), 40).await.unwrap(),
            "startup diagnostic"
        );
        let calls = fs::read_to_string(root.path().join("calls")).unwrap();
        assert_eq!(calls.lines().count(), 3);
        assert!(!calls.contains("agent") && !calls.contains("focus") && !calls.contains("send"));
    }

    #[tokio::test]
    async fn process_metadata_is_scoped_and_identity_checked() {
        let (root, herdr) = fixture(false, false);
        let process = herdr.pane_process_info(&target()).await.unwrap();
        assert_eq!(process["result"]["pid"], 123);
        assert_eq!(
            fs::read_to_string(root.path().join("calls"))
                .unwrap()
                .lines()
                .count(),
            3
        );
        let mut wrong = target();
        wrong.terminal_id = "different".into();
        assert!(herdr.pane_process_info(&wrong).await.is_err());
        assert_eq!(
            fs::read_to_string(root.path().join("calls"))
                .unwrap()
                .lines()
                .count(),
            4
        );
    }

    #[tokio::test]
    async fn rejects_invalid_and_mismatched_targets_before_terminal_reads() {
        let (root, herdr) = fixture(false, false);
        assert!(herdr.read_pane(&target(), 0).await.is_err());
        assert!(!root.path().join("calls").exists());
        let mut wrong = target();
        wrong.terminal_id = "different".into();
        assert!(herdr.read_pane(&wrong, 40).await.is_err());
        assert!(!root.path().join("read").exists());
    }

    #[tokio::test]
    async fn refuses_output_after_replacement_and_never_retries_native_errors() {
        let (root, herdr) = fixture(true, false);
        assert!(herdr.read_pane(&target(), 40).await.is_err());
        assert_eq!(
            fs::read_to_string(root.path().join("calls"))
                .unwrap()
                .lines()
                .count(),
            3
        );
        let (root, herdr) = fixture(false, true);
        assert!(herdr.read_pane(&target(), 40).await.is_err());
        assert_eq!(
            fs::read_to_string(root.path().join("calls"))
                .unwrap()
                .lines()
                .count(),
            2
        );
    }
}
