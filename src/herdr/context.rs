use super::Herdr;
use crate::model::validate_session;
use anyhow::{Result, ensure};

impl Herdr {
    /// Resolve only an explicit name or the native server's marked local default.
    pub async fn resolve_local_session(&self, requested: Option<&str>) -> Result<String> {
        if let Some(session) = requested {
            validate_session(session)?;
            return Ok(session.into());
        }
        let sessions = self.sessions().await?;
        let defaults: Vec<_> = sessions.iter().filter(|session| session.default).collect();
        ensure!(
            defaults.len() == 1,
            "native default session is missing or ambiguous; specify the session explicitly"
        );
        let session = defaults[0];
        ensure!(
            session.running && session.connection_error.is_none(),
            "native default session is unavailable; do not substitute another session"
        );
        validate_session(&session.name)?;
        Ok(session.name.clone())
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs;
    use std::os::unix::fs::PermissionsExt;

    fn native(sessions: serde_json::Value) -> (tempfile::TempDir, Herdr) {
        let root = tempfile::tempdir().unwrap();
        fs::write(
            root.path().join("reply"),
            serde_json::to_vec(&json!({"sessions":sessions})).unwrap(),
        )
        .unwrap();
        let program = root.path().join("herdr");
        fs::write(
            &program,
            format!(
                "#!/bin/sh\ncd '{}' || exit 1\nprintf '%s\\n' \"$*\" >> calls\ncat reply\n",
                root.path().display()
            ),
        )
        .unwrap();
        fs::set_permissions(&program, fs::Permissions::from_mode(0o700)).unwrap();
        (root, Herdr::new(program))
    }

    #[tokio::test]
    async fn explicit_names_validate_without_discovery_or_focus() {
        let (root, herdr) = native(json!([]));
        assert_eq!(
            herdr
                .resolve_local_session(Some("work.test"))
                .await
                .unwrap(),
            "work.test"
        );
        assert!(herdr.resolve_local_session(Some("")).await.is_err());
        assert!(herdr.resolve_local_session(Some("../bad")).await.is_err());
        assert!(!root.path().join("calls").exists());
    }

    #[tokio::test]
    async fn default_comes_from_metadata_not_a_guessed_name() {
        let (root, herdr) = native(json!([
            {"name":"default","default":false,"running":true},
            {"name":"chosen.local","default":true,"running":true}
        ]));
        assert_eq!(
            herdr.resolve_local_session(None).await.unwrap(),
            "chosen.local"
        );
        assert_eq!(
            fs::read_to_string(root.path().join("calls")).unwrap(),
            "session list --json\n"
        );
    }

    #[tokio::test]
    async fn missing_ambiguous_unavailable_or_invalid_defaults_are_not_substituted() {
        for sessions in [
            json!([]),
            json!([{"name":"other","default":false,"running":true}]),
            json!([{"name":"a","default":true,"running":true},{"name":"b","default":true,"running":false}]),
            json!([{"name":"a","default":true,"running":false},{"name":"b","default":false,"running":true}]),
            json!([{"name":"a","default":true,"running":true,"connection_error":"unreachable"}]),
            json!([{"name":"../bad","default":true,"running":true}]),
        ] {
            let (_root, herdr) = native(sessions);
            assert!(herdr.resolve_local_session(None).await.is_err());
        }
    }
}
