use crate::herdr::{AgentTarget, Herdr, PromptAcknowledgement};
use crate::store::Store;
use anyhow::{Context, Result, ensure};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct PiIdentity {
    pub session_id: String,
    pub session_file: Option<String>,
}

impl PiIdentity {
    pub fn validate(&self) -> Result<()> {
        ensure!(
            !self.session_id.is_empty()
                && self.session_id.len() <= 128
                && !self.session_id.chars().any(char::is_control),
            "invalid Pi session ID"
        );
        if let Some(file) = &self.session_file {
            ensure!(
                std::path::Path::new(file).is_absolute()
                    && file.len() <= 4096
                    && !file.chars().any(char::is_control),
                "invalid Pi session file"
            );
        }
        Ok(())
    }

    pub fn matches(&self, reference: &Value) -> bool {
        reference.get("agent").and_then(Value::as_str) == Some("pi")
            && match reference.get("kind").and_then(Value::as_str) {
                Some("id") => {
                    reference.get("value").and_then(Value::as_str) == Some(&self.session_id)
                }
                Some("path") => self.session_file.as_deref().is_some_and(|file| {
                    reference.get("value").and_then(Value::as_str) == Some(file)
                }),
                _ => false,
            }
    }
}

pub(crate) fn validate_message(text: &str) -> Result<()> {
    ensure!(
        !text.trim().is_empty()
            && text.len() <= 32_768
            && text
                .chars()
                .all(|character| !character.is_control() || matches!(character, '\n' | '\t')),
        "text must be nonblank, at most 32768 UTF-8 bytes, without controls except LF and tab"
    );
    Ok(())
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum MessageState {
    Queued,
    Uncertain {
        attempt_id: String,
        activation: String,
    },
    Delivered {
        attempt_id: String,
        entry_id: String,
        at_unix: u64,
    },
    Cancelled {
        reason: String,
        at_unix: u64,
    },
    Resolved {
        attempt_id: String,
        observation: MessageObservation,
        note: String,
        at_unix: u64,
    },
}

impl MessageState {
    pub fn label(&self) -> &'static str {
        match self {
            Self::Queued => "queued",
            Self::Uncertain { .. } => "uncertain",
            Self::Delivered { .. } => "delivered",
            Self::Cancelled { .. } => "cancelled",
            Self::Resolved { .. } => "resolved",
        }
    }

    pub(crate) fn terminal(&self) -> bool {
        matches!(
            self,
            Self::Delivered { .. } | Self::Cancelled { .. } | Self::Resolved { .. }
        )
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum MessageObservation {
    Delivered,
    NotDelivered,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct QueuedMessage {
    pub message_id: String,
    pub receiver_id: String,
    pub revision: u64,
    pub sequence: u64,
    pub target: AgentTarget,
    pub text: String,
    pub queued_at_unix: u64,
    pub state: MessageState,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReceiverAccess {
    pub receiver_id: String,
    pub activation: String,
    pub pi_session_id: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReceiverHandle {
    pub receiver_id: String,
    /// Activation ownership prevents an old extension runtime claiming new work.
    pub activation: String,
    pub identity: PiIdentity,
    pub target: AgentTarget,
    pub store_dir: String,
    pub wake_dir: String,
}

#[derive(Debug, Serialize)]
pub struct ReceiverCapability {
    pub receiver_id: String,
    pub accepting: bool,
    pub online: bool,
}

#[derive(Debug, Serialize)]
pub struct MessageHeader {
    pub receiver_id: String,
    pub message_id: String,
    pub revision: u64,
    pub sequence: u64,
    pub state: &'static str,
}

#[derive(Debug, Serialize)]
pub struct QueuedReceipt {
    pub target: AgentTarget,
    pub receiver_id: String,
    pub message_id: String,
    pub revision: u64,
    pub state: &'static str,
    pub queued: bool,
    pub acknowledged: bool,
    pub receiver_online: bool,
    pub notification_error: Option<String>,
}

#[derive(Debug, Serialize)]
#[serde(untagged)]
pub enum PromptReceipt {
    Native(PromptAcknowledgement),
    Queued(QueuedReceipt),
}

/// Ordinary messages use the receiving session's public Pi API when available.
/// Assignment dispatch keeps its separate prepared/submitted contract.
pub async fn send(
    store: Store,
    herdr: &Herdr,
    target: AgentTarget,
    text: String,
) -> Result<PromptReceipt> {
    target.validate()?;
    validate_message(&text)?;
    let lookup = store.clone();
    let candidate = target.clone();
    let registered =
        tokio::task::spawn_blocking(move || lookup.has_message_receiver(&candidate)).await??;
    if !registered {
        return herdr.prompt_settled_agent(&target, text).await
            .map(PromptReceipt::Native)
            .context("no compatible receiving companion is registered; busy workers require Pi message receiver support, not terminal input");
    }
    let current = herdr.checked_agent(&target).await?;
    ensure!(
        current.target.agent_session.is_some(),
        "a receiver exists for this terminal but its current conversation is unverified; inspect before sending, not terminal fallback"
    );
    let lookup = store.clone();
    let verified = current.target.clone();
    let capability =
        tokio::task::spawn_blocking(move || lookup.message_receiver(&verified)).await??;
    if capability.is_none() {
        return herdr.prompt_settled_agent(&current.target, text).await.map(PromptReceipt::Native)
            .context("no receiving companion matches this conversation; busy workers require a verified Pi receiver");
    }
    let enqueue = store.clone();
    let verified = current.target.clone();
    let message =
        tokio::task::spawn_blocking(move || enqueue.enqueue_message(&verified, text)).await??;
    Ok(PromptReceipt::Queued(message))
}

async fn receiving_target(herdr: &Herdr, target: &AgentTarget) -> Result<AgentTarget> {
    let snapshot = herdr.snapshot(&target.session).await?;
    let locations: Vec<_> = snapshot
        .agents
        .iter()
        .filter(|agent| agent.terminal_id == target.terminal_id)
        .collect();
    ensure!(
        locations.len() == 1,
        "receiving terminal is missing or ambiguous"
    );
    let current = herdr
        .inspect_agent(&target.session, &locations[0].pane_id)
        .await?;
    ensure!(
        current.target.terminal_id == target.terminal_id
            && current.target.agent == "pi"
            && current.target.agent_session == target.agent_session,
        "receiving native conversation changed"
    );
    Ok(current.target)
}

pub async fn claim(
    store: Store,
    herdr: &Herdr,
    access: ReceiverAccess,
    message_id: String,
    attempt_id: String,
) -> Result<QueuedMessage> {
    let lookup = store.clone();
    let key = access.clone();
    let receiver = tokio::task::spawn_blocking(move || lookup.receiver_handle(&key)).await??;
    receiving_target(herdr, &receiver.target)
        .await
        .context("message was not claimed")?;
    tokio::task::spawn_blocking(move || store.claim_message(&access, &message_id, &attempt_id))
        .await?
}

pub async fn register(
    store: Store,
    herdr: &Herdr,
    session: &str,
    pane_id: &str,
    identity: PiIdentity,
) -> Result<ReceiverHandle> {
    identity.validate()?;
    crate::model::validate_session(session)?;
    crate::model::validate_pane_id(pane_id)?;
    let launched = herdr.inspect_agent(session, pane_id).await;
    let target = match launched {
        Ok(current)
            if current.target.agent == "pi"
                && current
                    .target
                    .agent_session
                    .as_ref()
                    .is_some_and(|reference| identity.matches(reference)) =>
        {
            current.target
        }
        _ => {
            // Launch-time aliases can be reused after a move. Recover only an
            // unambiguous prior binding, then verify its stable native terminal.
            let lookup = store.clone();
            let namespace = session.to_owned();
            let key = identity.clone();
            let known =
                tokio::task::spawn_blocking(move || lookup.known_message_target(&namespace, &key))
                    .await??;
            let known = known.context("native conversation identity does not match this Pi session; no receiver was registered")?;
            receiving_target(herdr, &known).await.context("native conversation identity does not match this Pi session; no receiver was registered")?
        }
    };
    tokio::task::spawn_blocking(move || store.register_message_receiver(target, identity)).await?
}
