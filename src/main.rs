use std::io::{self, Write};
use std::path::PathBuf;

use anyhow::{Context, Result};
use clap::{Args as ClapArgs, Parser, Subcommand, ValueEnum};
use heeler::{
    assets,
    binding::McpBinding,
    herdr::Herdr,
    mcp::Heeler,
    messages::{self, PiIdentity, ReceiverAccess},
    store::Store,
};
use rmcp::ServiceExt;
use serde::Serialize;

/// Heeler's stdio MCP entry point, launched by your coding-agent harness.
#[derive(Parser)]
#[command(version, about)]
struct Args {
    /// Directory for private coordination state. Defaults to OS local data/heeler.
    #[arg(long, env = "HEELER_STATE_DIR")]
    state_dir: Option<PathBuf>,
    /// Local herdr executable; never a shell command string.
    #[arg(long, env = "HEELER_HERDR_BIN", default_value = "herdr")]
    herdr_bin: PathBuf,
    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Subcommand)]
enum Command {
    /// Print portable instructions or a native MCP binding without accessing state or herdr.
    Export {
        #[arg(value_enum)]
        format: ExportFormat,
    },
    /// Render a private staged client configuration; never modify its input.
    Render {
        #[command(subcommand)]
        action: RenderCommand,
    },
    /// Read durable attention as JSON; no model, pane or report-file access.
    Attention {
        #[arg(long, value_enum, default_value = "lead")]
        audience: AttentionAudience,
        /// Repeat for a union of workstreams; omit for a one-shot global lead read.
        #[arg(long)]
        workstream_id: Vec<String>,
        #[arg(long)]
        assignment_id: Option<String>,
    },
    /// Session-bound stock-Pi message receiver protocol. Outputs JSON only.
    Receiver {
        #[command(subcommand)]
        action: ReceiverCommand,
    },
}

#[derive(Subcommand)]
enum RenderCommand {
    Codex {
        #[arg(long)]
        input: PathBuf,
        #[arg(long)]
        output: PathBuf,
        #[arg(long)]
        replace_command: Option<String>,
        #[arg(long)]
        keep_args: bool,
    },
}

#[derive(Clone, Copy, ValueEnum)]
enum AttentionAudience {
    Lead,
    Worker,
}

#[derive(Clone, Copy, ValueEnum)]
enum ExportFormat {
    Lead,
    Skill,
    Bootstrap,
    Mcp,
}

#[derive(ClapArgs)]
struct ReceiverArgs {
    #[arg(long)]
    receiver_id: String,
    #[arg(long)]
    activation: String,
    #[arg(long)]
    pi_session_id: String,
}

impl From<ReceiverArgs> for ReceiverAccess {
    fn from(value: ReceiverArgs) -> Self {
        Self {
            receiver_id: value.receiver_id,
            activation: value.activation,
            pi_session_id: value.pi_session_id,
        }
    }
}

#[derive(Subcommand)]
enum ReceiverCommand {
    Register {
        #[arg(long, env = "HERDR_SESSION")]
        session: Option<String>,
        #[arg(long)]
        pane_id: String,
        #[arg(long)]
        pi_session_id: String,
        #[arg(long)]
        pi_session_file: Option<String>,
    },
    Poll {
        #[command(flatten)]
        receiver: ReceiverArgs,
    },
    Claim {
        #[command(flatten)]
        receiver: ReceiverArgs,
        #[arg(long)]
        message_id: String,
        #[arg(long)]
        attempt_id: String,
    },
    Acknowledge {
        #[command(flatten)]
        receiver: ReceiverArgs,
        #[arg(long)]
        message_id: String,
        #[arg(long)]
        attempt_id: String,
        #[arg(long)]
        entry_id: String,
    },
    Stop {
        #[command(flatten)]
        receiver: ReceiverArgs,
        #[arg(long)]
        disable: bool,
    },
}

fn state_directory(path: Option<PathBuf>) -> Result<PathBuf> {
    Ok(match path {
        Some(path) => path,
        None => dirs::data_local_dir()
            .context("no local data directory; specify --state-dir")?
            .join("heeler"),
    })
}

fn state_store(path: Option<PathBuf>) -> Result<Store> {
    Ok(Store::new(state_directory(path)?))
}

fn runtime() -> Result<tokio::runtime::Runtime> {
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()
        .context("could not start Heeler runtime")
}

fn print_json(value: &impl Serialize) -> Result<()> {
    let mut output = io::stdout().lock();
    serde_json::to_writer(&mut output, value)?;
    output.write_all(b"\n")?;
    output.flush()?;
    Ok(())
}

fn receiver(store: Store, herdr: Herdr, action: ReceiverCommand) -> Result<()> {
    match action {
        ReceiverCommand::Register {
            session,
            pane_id,
            pi_session_id,
            pi_session_file,
        } => {
            let identity = PiIdentity {
                session_id: pi_session_id,
                session_file: pi_session_file,
            };
            print_json(&runtime()?.block_on(async {
                // Reject invalid caller context before discovering a default.
                identity.validate()?;
                heeler::model::validate_pane_id(&pane_id)?;
                let session = herdr.resolve_local_session(session.as_deref()).await?;
                messages::register(store, &herdr, &session, &pane_id, identity).await
            })?)
        }
        ReceiverCommand::Poll { receiver } => print_json(&store.receiver_poll(&receiver.into())?),
        ReceiverCommand::Claim {
            receiver,
            message_id,
            attempt_id,
        } => print_json(&runtime()?.block_on(messages::claim(
            store,
            &herdr,
            receiver.into(),
            message_id,
            attempt_id,
        ))?),
        ReceiverCommand::Acknowledge {
            receiver,
            message_id,
            attempt_id,
            entry_id,
        } => print_json(&store.acknowledge_message(
            &receiver.into(),
            &message_id,
            &attempt_id,
            &entry_id,
        )?),
        ReceiverCommand::Stop { receiver, disable } => {
            store.stop_message_receiver(&receiver.into(), disable)?;
            print_json(&serde_json::json!({"stopped": true}))
        }
    }
}

fn main() -> Result<()> {
    let args = Args::try_parse().unwrap_or_else(|error| {
        if error.use_stderr() {
            eprintln!(
                "{}",
                error.to_string().chars().take(4096).collect::<String>()
            );
            std::process::exit(error.exit_code());
        }
        error.exit()
    });
    match args.command {
        Some(Command::Export { format }) => {
            let mut output = io::stdout().lock();
            match format {
                ExportFormat::Lead => assets::write_lead(&mut output)?,
                ExportFormat::Skill => assets::write_skill(&mut output)?,
                ExportFormat::Bootstrap => assets::write_bootstrap(&mut output)?,
                ExportFormat::Mcp => {
                    let binding = McpBinding::new(
                        &std::env::current_exe()?,
                        &args.herdr_bin,
                        &state_directory(args.state_dir)?,
                    )?;
                    serde_json::to_writer(&mut output, &binding)?;
                    output.write_all(b"\n")?;
                }
            }
            output
                .flush()
                .context("could not flush exported instructions")?;
            Ok(())
        }
        Some(Command::Render {
            action:
                RenderCommand::Codex {
                    input,
                    output,
                    replace_command,
                    keep_args,
                },
        }) => {
            let binding = McpBinding::new(
                &std::env::current_exe()?,
                &args.herdr_bin,
                &state_directory(args.state_dir)?,
            )?;
            print_json(&heeler::binding::codex::render_file(
                &input,
                &output,
                &binding,
                replace_command.as_deref(),
                keep_args,
            )?)
        }
        Some(Command::Attention {
            audience,
            workstream_id,
            assignment_id,
        }) => {
            let audience = match audience {
                AttentionAudience::Lead => heeler::handoff::Audience::Lead,
                AttentionAudience::Worker => heeler::handoff::Audience::Worker,
            };
            print_json(&state_store(args.state_dir)?.attention_existing(
                audience,
                &workstream_id.iter().map(String::as_str).collect::<Vec<_>>(),
                assignment_id.as_deref(),
            )?)
        }
        Some(Command::Receiver { action }) => receiver(
            state_store(args.state_dir)?,
            Herdr::new(args.herdr_bin),
            action,
        ),
        None => runtime()?.block_on(async {
            let service = Heeler::new(state_store(args.state_dir)?, Herdr::new(args.herdr_bin))
                .serve(rmcp::transport::stdio())
                .await?;
            service.waiting().await?;
            Ok(())
        }),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn static_exports_are_optional_and_reject_extra_controls() {
        assert!(Args::try_parse_from(["heeler"]).unwrap().command.is_none());
        for name in ["lead", "skill", "bootstrap", "mcp"] {
            assert!(matches!(
                Args::try_parse_from(["heeler", "export", name])
                    .unwrap()
                    .command,
                Some(Command::Export { .. })
            ));
        }
        for args in [
            vec!["heeler", "export"],
            vec!["heeler", "export", "unknown"],
            vec!["heeler", "export", "lead", "extra"],
            vec!["heeler", "export", "skill", "--output", "somewhere"],
            vec!["heeler", "install"],
        ] {
            assert!(Args::try_parse_from(args).is_err());
        }
    }
}
