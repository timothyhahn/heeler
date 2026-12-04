//! Install-time TOML rendering. Never edits the user's input or emits its contents.
use super::McpBinding;
use anyhow::{Context, Result, anyhow, ensure};
use serde::Serialize;
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{Read, Write};
use std::path::Path;
use toml_edit::{Array, DocumentMut, InlineTable, Item, Table, Value};

const MAX_CONFIG: u64 = 16 * 1024 * 1024;

pub struct Rendered {
    pub content: String,
    pub changed: bool,
    pub created_entry: bool,
}

#[derive(Debug, Serialize)]
pub struct RenderReceipt {
    pub changed: bool,
    pub created_entry: bool,
    pub output_written: bool,
}

pub fn render(
    source: &str,
    binding: &McpBinding,
    expected: Option<&str>,
    keep_args: bool,
) -> Result<Rendered> {
    ensure!(
        source.len() as u64 <= MAX_CONFIG,
        "Codex configuration exceeds limit"
    );
    // Parser diagnostics contain source snippets, potentially including credentials.
    let mut document = source
        .parse::<DocumentMut>()
        .map_err(|_| anyhow!("invalid Codex TOML; input left untouched"))?;
    if !document.contains_key("mcp_servers") {
        ensure!(
            expected.is_none() && !keep_args,
            "expected existing MCP entry is absent"
        );
        document["mcp_servers"] = Item::Table(Table::new());
    }
    let servers = document
        .get_mut("mcp_servers")
        .and_then(Item::as_table_like_mut)
        .context("mcp_servers is not a table; input left untouched")?;
    let created_entry = !servers.contains_key("heeler");
    if created_entry {
        ensure!(
            expected.is_none() && !keep_args,
            "expected existing MCP entry is absent"
        );
        let mut entry = InlineTable::new();
        entry.insert("command", Value::from(binding.command.clone()));
        let mut arguments = Array::new();
        for argument in &binding.args {
            arguments.push(argument.as_str());
        }
        entry.insert("args", Value::Array(arguments));
        servers.insert("heeler", Item::Value(Value::InlineTable(entry)));
    } else {
        let entry = servers
            .get_mut("heeler")
            .and_then(Item::as_table_like_mut)
            .context("existing MCP entry is not a table; input left untouched")?;
        ensure!(
            ![
                "url",
                "http_headers",
                "env_http_headers",
                "bearer_token_env_var"
            ]
            .iter()
            .any(|key| entry.contains_key(key)),
            "remote/auth-bearing MCP entry cannot be replaced"
        );
        for key in ["type", "transport"] {
            if let Some(value) = entry.get(key) {
                ensure!(
                    value.as_str() == Some("stdio"),
                    "non-stdio MCP entry cannot be replaced"
                );
            }
        }
        let prior = entry
            .get("command")
            .and_then(Item::as_str)
            .context("existing MCP command is invalid")?
            .to_owned();
        let arguments = match entry.get("args") {
            None => Vec::new(),
            Some(value) => value
                .as_array()
                .context("existing MCP arguments are invalid")?
                .iter()
                .map(|value| {
                    value
                        .as_str()
                        .map(str::to_owned)
                        .context("existing MCP arguments are invalid")
                })
                .collect::<Result<Vec<_>>>()?,
        };
        if let Some(expected) = expected {
            ensure!(
                prior == expected,
                "expected prior MCP command does not match"
            );
        }
        ensure!(
            !keep_args || expected.is_some(),
            "keeping prior arguments requires a pinned command"
        );
        ensure!(
            arguments == binding.args || keep_args,
            "existing MCP arguments differ; input left untouched"
        );
        if prior == binding.command {
            return Ok(Rendered {
                content: source.into(),
                changed: false,
                created_entry: false,
            });
        }
        ensure!(
            expected.is_some(),
            "replacing an MCP command requires an explicit prior-command pin"
        );
        let command = entry
            .get_mut("command")
            .and_then(Item::as_value_mut)
            .context("existing command is invalid")?;
        let decor = command.decor().clone();
        let mut replacement = Value::from(binding.command.clone());
        *replacement.decor_mut() = decor;
        *command = replacement;
    }
    let content = document.to_string();
    ensure!(
        content.len() as u64 <= MAX_CONFIG,
        "rendered Codex configuration exceeds limit"
    );
    Ok(Rendered {
        content,
        changed: true,
        created_entry,
    })
}

fn same_file(left: &Metadata, right: &Metadata) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        left.dev() == right.dev()
            && left.ino() == right.ino()
            && left.nlink() == 1
            && right.nlink() == 1
            && left.len() == right.len()
            && left.mtime() == right.mtime()
            && left.mtime_nsec() == right.mtime_nsec()
            && left.ctime() == right.ctime()
            && left.ctime_nsec() == right.ctime_nsec()
    }
    #[cfg(not(unix))]
    {
        left.len() == right.len() && left.modified().ok() == right.modified().ok()
    }
}

fn read_source(path: &Path) -> Result<String> {
    let before = fs::symlink_metadata(path)?;
    ensure!(
        before.file_type().is_file() && before.len() <= MAX_CONFIG,
        "input must be a bounded regular non-symlink file"
    );
    let mut file = File::open(path)?;
    ensure!(
        same_file(&before, &file.metadata()?),
        "input identity changed or is hard-linked"
    );
    let mut bytes = Vec::new();
    (&mut file).take(MAX_CONFIG + 1).read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 <= MAX_CONFIG && same_file(&before, &file.metadata()?),
        "input changed during inspection"
    );
    String::from_utf8(bytes).map_err(|_| anyhow!("Codex input must be UTF-8; input left untouched"))
}

/// Transform an explicit staged input into a new private staged output, not a user-file update.
pub fn render_file(
    input: &Path,
    output: &Path,
    binding: &McpBinding,
    expected: Option<&str>,
    keep_args: bool,
) -> Result<RenderReceipt> {
    let source = read_source(input)?;
    let rendered = render(&source, binding, expected, keep_args)?;
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options
        .open(output)
        .context("output must be a new private staging file")?;
    file.write_all(rendered.content.as_bytes())
        .context("staging output may be partial; input is unchanged")?;
    file.sync_all()
        .context("staging output may exist; input is unchanged")?;
    #[cfg(unix)]
    {
        File::open(
            output
                .parent()
                .filter(|path| !path.as_os_str().is_empty())
                .unwrap_or(Path::new(".")),
        )?
        .sync_all()
        .context("staging output exists but directory sync failed; input is unchanged")?;
    }
    Ok(RenderReceipt {
        changed: rendered.changed,
        created_entry: rendered.created_entry,
        output_written: true,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn binding() -> McpBinding {
        McpBinding {
            command: "/new/bin/heeler".into(),
            args: vec!["--state-dir".into(), "/profile".into()],
        }
    }

    #[test]
    fn adds_to_occupied_configuration_without_dropping_other_data() {
        let original = "# preferences\nmodel = 'chosen'\n[mcp_servers.other]\ncommand = '/other' # keep\n[model_providers.private]\napi_key = 'SYNTHETIC-SECRET'\n";
        let result = render(original, &binding(), None, false).unwrap();
        assert!(result.created_entry && result.changed);
        assert!(result.content.contains("# preferences") && result.content.contains("# keep"));
        let parsed = result.content.parse::<DocumentMut>().unwrap();
        assert_eq!(
            parsed["mcp_servers"]["other"]["command"].as_str(),
            Some("/other")
        );
        assert_eq!(
            parsed["model_providers"]["private"]["api_key"].as_str(),
            Some("SYNTHETIC-SECRET")
        );
        assert_eq!(
            parsed["mcp_servers"]["heeler"]["command"].as_str(),
            Some("/new/bin/heeler")
        );
    }

    #[test]
    fn updates_only_a_pinned_command_and_retains_comments_and_options() {
        let original = "[mcp_servers.heeler]\ncommand = '/old/bin/heeler' # command comment\nargs = ['--state-dir', '/profile']\nenabled = false\nstartup_timeout_sec = 40\n[mcp_servers.heeler.env]\nTOKEN = 'secret' # private\n";
        assert!(render(original, &binding(), None, false).is_err());
        assert!(render(original, &binding(), Some("/wrong"), false).is_err());
        let result = render(original, &binding(), Some("/old/bin/heeler"), false).unwrap();
        assert!(!result.created_entry);
        assert!(
            result.content.contains("# command comment")
                && result.content.contains("TOKEN = 'secret' # private")
        );
        assert!(
            result.content.contains("enabled = false")
                && result.content.contains("startup_timeout_sec = 40")
        );
        let unchanged = render(&result.content, &binding(), None, false).unwrap();
        assert!(!unchanged.changed);
        assert_eq!(unchanged.content, result.content);
    }

    #[test]
    fn handles_inline_and_dotted_tables_and_keeps_legacy_arguments_explicitly() {
        for source in [
            "mcp_servers.heeler = { command = '/old', env = { TOKEN = 'keep' } }\n",
            "mcp_servers = { other = {command = '/other'}, heeler = {command = '/old'} }\n",
        ] {
            assert!(render(source, &binding(), Some("/old"), false).is_err());
            let result = render(source, &binding(), Some("/old"), true).unwrap();
            let parsed = result.content.parse::<DocumentMut>().unwrap();
            assert_eq!(
                parsed["mcp_servers"]["heeler"]["command"].as_str(),
                Some("/new/bin/heeler")
            );
            assert!(parsed["mcp_servers"]["heeler"].get("args").is_none());
        }
        assert!(render("", &binding(), Some("/old"), true).is_err());
    }

    #[test]
    fn refuses_remote_malformed_and_unpinned_changes_without_source_diagnostics() {
        for source in [
            "mcp_servers = 3",
            "mcp_servers.heeler = 'bad'",
            "[mcp_servers.heeler]\nurl = 'https://secret.invalid'",
            "[mcp_servers.heeler]\ncommand='/old'\nargs=[3]",
            "secret='SYNTHETIC-PRIVATE'\nbroken=[",
        ] {
            let error = render(source, &binding(), Some("/old"), true)
                .err()
                .unwrap()
                .to_string();
            assert!(!error.contains("SYNTHETIC-PRIVATE") && !error.contains("secret.invalid"));
        }
    }

    #[test]
    fn no_op_preserves_every_byte_and_special_values_round_trip() {
        let source = "# keep\r\n[mcp_servers.heeler]\r\ncommand='/new/bin/heeler'\r\nargs=['--state-dir','/profile']\r\n";
        assert_eq!(
            render(source, &binding(), None, false).unwrap().content,
            source
        );
        let special = McpBinding {
            command: "/bin/space \"quoted\" 雪".into(),
            args: vec!["\n\t\\literal".into()],
        };
        let rendered = render("", &special, None, false).unwrap();
        let parsed = rendered.content.parse::<DocumentMut>().unwrap();
        assert_eq!(
            parsed["mcp_servers"]["heeler"]["command"].as_str(),
            Some(special.command.as_str())
        );
        assert_eq!(
            parsed["mcp_servers"]["heeler"]["args"][0].as_str(),
            Some(special.args[0].as_str())
        );
    }

    #[test]
    fn files_are_exclusive_private_and_never_overwrite_input_or_existing_output() {
        let root = tempfile::tempdir().unwrap();
        let input = root.path().join("original");
        let output = root.path().join("candidate");
        fs::write(&input, "model = 'keep'\n").unwrap();
        let receipt = render_file(&input, &output, &binding(), None, false).unwrap();
        assert!(receipt.created_entry && receipt.output_written);
        assert_eq!(fs::read_to_string(&input).unwrap(), "model = 'keep'\n");
        let bytes = fs::read(&output).unwrap();
        assert!(render_file(&input, &output, &binding(), None, false).is_err());
        assert_eq!(fs::read(&output).unwrap(), bytes);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(
                fs::metadata(&output).unwrap().permissions().mode() & 0o777,
                0o600
            );
            let link = root.path().join("link");
            std::os::unix::fs::symlink(&input, &link).unwrap();
            assert!(render_file(&link, &root.path().join("bad"), &binding(), None, false).is_err());
            assert!(!root.path().join("bad").exists());
            fs::hard_link(&input, root.path().join("hard")).unwrap();
            assert!(
                render_file(&input, &root.path().join("bad"), &binding(), None, false).is_err()
            );
        }
    }
}
