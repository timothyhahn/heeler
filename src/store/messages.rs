use super::{Store, create_state_dir, sync_directory};
use crate::herdr::AgentTarget;
use crate::messages::{
    MessageHeader, MessageObservation, MessageState, PiIdentity, QueuedMessage, QueuedReceipt,
    ReceiverAccess, ReceiverCapability, ReceiverHandle, validate_message,
};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize, de::DeserializeOwned};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use uuid::Uuid;

const MAX_MAILBOX_BYTES: u64 = 16 * 1024 * 1024;
const LEASE_SECONDS: u64 = 30;

#[cfg(test)]
mod tests;

#[derive(Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Mailbox {
    version: u32,
    receivers: Vec<Receiver>,
    messages: Vec<QueuedMessage>,
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Receiver {
    handle: ReceiverHandle,
    next_sequence: u64,
    expires_at_unix: u64,
    accepting: bool,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct History {
    version: u32,
    message: QueuedMessage,
}

#[derive(Debug, Serialize)]
pub struct ReceiverPoll {
    pub receiver: ReceiverHandle,
    pub head: Option<QueuedMessage>,
}

fn now() -> Result<u64> {
    Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs())
}

fn id(value: &str) -> Result<()> {
    ensure!(
        Uuid::parse_str(value).is_ok_and(|uuid| uuid.to_string() == value),
        "invalid mailbox UUID"
    );
    Ok(())
}

fn same_conversation(left: &AgentTarget, right: &AgentTarget) -> bool {
    left.session == right.session
        && left.terminal_id == right.terminal_id
        && left.agent == right.agent
        && left.agent_session.is_some()
        && left.agent_session == right.agent_session
}

fn read_json<T: DeserializeOwned>(path: &Path) -> Result<T> {
    ensure!(
        fs::symlink_metadata(path)?.file_type().is_file(),
        "mailbox data is not a regular file"
    );
    let mut bytes = Vec::new();
    File::open(path)?
        .take(MAX_MAILBOX_BYTES + 1)
        .read_to_end(&mut bytes)?;
    ensure!(
        bytes.len() as u64 <= MAX_MAILBOX_BYTES,
        "mailbox data exceeds size limit"
    );
    serde_json::from_slice(&bytes).context("invalid mailbox data; original left untouched")
}

fn replace_json(path: &Path, value: &impl Serialize) -> Result<()> {
    let directory = path.parent().context("mailbox parent missing")?;
    let bytes = serde_json::to_vec_pretty(value)?;
    ensure!(
        bytes.len() as u64 <= MAX_MAILBOX_BYTES,
        "mailbox data exceeds size limit"
    );
    let mut temporary = tempfile::NamedTempFile::new_in(directory)?;
    temporary.write_all(&bytes)?;
    temporary.as_file().sync_all()?;
    temporary.persist(path)?;
    sync_directory(directory)
        .context("mailbox was replaced but directory sync failed; reread before retrying")
}

impl Mailbox {
    fn validate(&self) -> Result<()> {
        ensure!(self.version == 1, "unsupported mailbox version");
        let mut receivers = std::collections::HashSet::new();
        for receiver in &self.receivers {
            id(&receiver.handle.receiver_id)?;
            id(&receiver.handle.activation)?;
            receiver.handle.identity.validate()?;
            receiver.handle.target.validate()?;
            ensure!(
                receiver.handle.target.agent == "pi"
                    && receiver
                        .handle
                        .target
                        .agent_session
                        .as_ref()
                        .is_some_and(|reference| receiver.handle.identity.matches(reference)),
                "mailbox receiver identity mismatch"
            );
            ensure!(
                receivers.insert(&receiver.handle.receiver_id),
                "duplicate message receiver"
            );
        }
        let mut messages = std::collections::HashSet::new();
        for message in &self.messages {
            validate_record(message)?;
            ensure!(
                receivers.contains(&message.receiver_id),
                "message references a missing receiver"
            );
            let receiver = self
                .receivers
                .iter()
                .find(|receiver| receiver.handle.receiver_id == message.receiver_id)
                .context("message receiver missing")?;
            ensure!(
                same_conversation(&receiver.handle.target, &message.target),
                "pending message conversation differs from its receiver"
            );
            ensure!(
                messages.insert(&message.message_id),
                "duplicate queued message"
            );
        }
        Ok(())
    }

    fn receiver(&self, access: &ReceiverAccess) -> Result<&Receiver> {
        let receiver_id = access.receiver_id.as_str();
        let activation = access.activation.as_str();
        let pi_session_id = access.pi_session_id.as_str();
        id(receiver_id)?;
        id(activation)?;
        let receiver = self
            .receivers
            .iter()
            .find(|receiver| receiver.handle.receiver_id == receiver_id)
            .context("message receiver not found")?;
        ensure!(
            receiver.handle.activation == activation
                && receiver.handle.identity.session_id == pi_session_id,
            "message receiver activation or Pi conversation changed"
        );
        Ok(receiver)
    }
}

fn validate_record(message: &QueuedMessage) -> Result<()> {
    id(&message.message_id)?;
    id(&message.receiver_id)?;
    message.target.validate()?;
    validate_message(&message.text)?;
    ensure!(
        message.revision > 0 && message.sequence > 0,
        "invalid message revision/sequence"
    );
    match &message.state {
        MessageState::Uncertain {
            attempt_id,
            activation,
        } => {
            id(attempt_id)?;
            id(activation)?;
        }
        MessageState::Delivered {
            attempt_id,
            entry_id,
            ..
        } => {
            id(attempt_id)?;
            ensure!(
                !entry_id.is_empty()
                    && entry_id.len() <= 128
                    && !entry_id.chars().any(char::is_control),
                "invalid message conversation receipt"
            );
        }
        MessageState::Cancelled { reason: note, .. } | MessageState::Resolved { note, .. } => {
            if let MessageState::Resolved { attempt_id, .. } = &message.state {
                id(attempt_id)?;
            }
            ensure!(
                !note.trim().is_empty() && note.len() <= 8192 && !note.contains('\0'),
                "invalid message terminal note"
            );
        }
        MessageState::Queued => {}
    }
    Ok(())
}

impl Store {
    fn mailbox_path(&self) -> PathBuf {
        self.root.join("mailbox.json")
    }

    fn mailbox_exists(&self) -> Result<bool> {
        match fs::symlink_metadata(self.mailbox_path()) {
            Ok(_) => Ok(true),
            Err(error)
                if matches!(
                    error.kind(),
                    std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory
                ) =>
            {
                Ok(false)
            }
            Err(error) => Err(error.into()),
        }
    }

    fn read_mailbox(&self) -> Result<Mailbox> {
        let path = self.mailbox_path();
        if !self.mailbox_exists()? {
            return Ok(Mailbox {
                version: 1,
                ..Mailbox::default()
            });
        }
        let mailbox: Mailbox = read_json(&path)?;
        mailbox.validate()?;
        Ok(mailbox)
    }

    fn save_mailbox(&self, mailbox: &Mailbox) -> Result<()> {
        mailbox.validate()?;
        replace_json(&self.mailbox_path(), mailbox)
    }

    fn history_path(&self, receiver_id: &str, message_id: &str) -> Result<PathBuf> {
        id(receiver_id)?;
        id(message_id)?;
        let directory = self.root.join("messages");
        ensure!(
            !directory.is_symlink(),
            "message history directory must not be a symlink"
        );
        Ok(directory.join(format!("{receiver_id}.{message_id}.json")))
    }

    fn history(&self, receiver_id: &str, message_id: &str) -> Result<Option<QueuedMessage>> {
        let path = self.history_path(receiver_id, message_id)?;
        match fs::symlink_metadata(&path) {
            Ok(_) => {}
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error.into()),
        }
        let history: History = read_json(&path)?;
        validate_record(&history.message)?;
        ensure!(
            history.version == 1
                && history.message.receiver_id == receiver_id
                && history.message.message_id == message_id
                && history.message.state.terminal(),
            "message history identity/state mismatch"
        );
        Ok(Some(history.message))
    }

    fn retained(&self, pending: &QueuedMessage) -> Result<Option<QueuedMessage>> {
        let Some(history) = self.history(&pending.receiver_id, &pending.message_id)? else {
            return Ok(None);
        };
        ensure!(
            history.target == pending.target
                && history.text == pending.text
                && history.sequence == pending.sequence
                && history.queued_at_unix == pending.queued_at_unix,
            "message history conflicts with pending definition"
        );
        Ok(Some(history))
    }

    fn remove_retained(&self, mailbox: &mut Mailbox) -> Result<()> {
        let mut pending = Vec::new();
        for message in mailbox.messages.drain(..) {
            if self.retained(&message)?.is_none() {
                pending.push(message);
            }
        }
        mailbox.messages = pending;
        Ok(())
    }

    fn retain_terminal(
        &self,
        mailbox: &mut Mailbox,
        message: QueuedMessage,
    ) -> Result<QueuedMessage> {
        ensure!(
            message.state.terminal(),
            "only terminal messages enter history"
        );
        let path = self.history_path(&message.receiver_id, &message.message_id)?;
        let directory = path.parent().context("history parent missing")?;
        create_state_dir(directory)?;
        if let Some(existing) = self.history(&message.receiver_id, &message.message_id)? {
            ensure!(
                existing == message,
                "terminal message history cannot be rewritten"
            );
        } else {
            let bytes = serde_json::to_vec_pretty(&History {
                version: 1,
                message: message.clone(),
            })?;
            ensure!(
                bytes.len() as u64 <= MAX_MAILBOX_BYTES,
                "message history exceeds size limit"
            );
            let mut file = tempfile::NamedTempFile::new_in(directory)?;
            file.write_all(&bytes)?;
            file.as_file().sync_all()?;
            file.persist_noclobber(&path)?;
            sync_directory(directory)?;
        }
        // History is authoritative before a pending entry is removed. A failed
        // second write cannot cause the receiver to send the message again.
        mailbox
            .messages
            .retain(|pending| pending.message_id != message.message_id);
        self.save_mailbox(mailbox)
            .context("message receipt retained; reread before retrying")?;
        Ok(message)
    }

    pub fn message_receiver(&self, target: &AgentTarget) -> Result<Option<ReceiverCapability>> {
        if !self.mailbox_exists()? {
            return Ok(None);
        }
        let _lock = self.lock_existing()?;
        let mailbox = self.read_mailbox()?;
        let matches: Vec<_> = mailbox
            .receivers
            .iter()
            .filter(|receiver| same_conversation(&receiver.handle.target, target))
            .collect();
        ensure!(
            matches.len() <= 1,
            "ambiguous receiving conversation; inspect receiver state"
        );
        let time = now()?;
        Ok(matches.first().map(|receiver| ReceiverCapability {
            receiver_id: receiver.handle.receiver_id.clone(),
            accepting: receiver.accepting,
            online: receiver.expires_at_unix >= time,
        }))
    }

    pub fn message_list(&self, receiver_id: &str) -> Result<Vec<MessageHeader>> {
        id(receiver_id)?;
        let _lock = self.lock_existing()?;
        let mailbox = self.read_mailbox()?;
        let mut rows = Vec::new();
        for message in &mailbox.messages {
            if message.receiver_id == receiver_id && self.retained(message)?.is_none() {
                rows.push(MessageHeader {
                    receiver_id: receiver_id.into(),
                    message_id: message.message_id.clone(),
                    revision: message.revision,
                    sequence: message.sequence,
                    state: message.state.label(),
                });
            }
        }
        rows.sort_by_key(|message| message.sequence);
        Ok(rows)
    }

    pub fn known_message_target(
        &self,
        session: &str,
        identity: &PiIdentity,
    ) -> Result<Option<AgentTarget>> {
        if !self.mailbox_exists()? {
            return Ok(None);
        }
        let _lock = self.lock_existing()?;
        let mailbox = self.read_mailbox()?;
        let matches: Vec<_> = mailbox
            .receivers
            .iter()
            .filter(|receiver| {
                receiver.handle.target.session == session && &receiver.handle.identity == identity
            })
            .collect();
        ensure!(
            matches.len() <= 1,
            "multiple registered terminals match this Pi conversation; inspect ownership before registering"
        );
        Ok(matches
            .first()
            .map(|receiver| receiver.handle.target.clone()))
    }

    pub fn has_message_receiver(&self, target: &AgentTarget) -> Result<bool> {
        if !self.mailbox_exists()? {
            return Ok(false);
        }
        let _lock = self.lock_existing()?;
        let mailbox = self.read_mailbox()?;
        Ok(mailbox.receivers.iter().any(|receiver| {
            let stored = &receiver.handle.target;
            stored.session == target.session
                && stored.terminal_id == target.terminal_id
                && stored.agent == target.agent
                && target
                    .agent_session
                    .as_ref()
                    .is_none_or(|reference| stored.agent_session.as_ref() == Some(reference))
        }))
    }

    pub fn register_message_receiver(
        &self,
        target: AgentTarget,
        identity: PiIdentity,
    ) -> Result<ReceiverHandle> {
        target.validate()?;
        identity.validate()?;
        ensure!(
            target.agent == "pi"
                && target
                    .agent_session
                    .as_ref()
                    .is_some_and(|reference| identity.matches(reference)),
            "Pi receiver identity mismatch"
        );
        let _lock = self.lock()?;
        let mut mailbox = self.read_mailbox()?;
        self.remove_retained(&mut mailbox)?;
        let position = mailbox.receivers.iter().position(|receiver| {
            same_conversation(&receiver.handle.target, &target)
                && receiver.handle.identity == identity
        });
        let receiver_id = position
            .map(|index| mailbox.receivers[index].handle.receiver_id.clone())
            .unwrap_or_else(|| Uuid::new_v4().to_string());
        let wake = self.root.join("messages/wake");
        ensure!(
            !self.root.join("messages").is_symlink() && !wake.is_symlink(),
            "message directories must not be symlinks"
        );
        create_state_dir(&wake)?;
        let handle = ReceiverHandle {
            receiver_id,
            activation: Uuid::new_v4().to_string(),
            identity,
            target,
            store_dir: fs::canonicalize(&self.root)?.to_string_lossy().into(),
            wake_dir: fs::canonicalize(wake)?.to_string_lossy().into(),
        };
        let entry = Receiver {
            handle: handle.clone(),
            next_sequence: position.map_or(0, |index| mailbox.receivers[index].next_sequence),
            expires_at_unix: now()?.saturating_add(LEASE_SECONDS),
            accepting: true,
        };
        if let Some(position) = position {
            mailbox.receivers[position] = entry;
        } else {
            if mailbox.receivers.len() >= 1024 {
                let time = now()?;
                mailbox.receivers.retain(|receiver| {
                    receiver.expires_at_unix >= time
                        || mailbox
                            .messages
                            .iter()
                            .any(|message| message.receiver_id == receiver.handle.receiver_id)
                });
            }
            ensure!(
                mailbox.receivers.len() < 1024,
                "too many active message receivers"
            );
            mailbox.receivers.push(entry);
        }
        self.save_mailbox(&mailbox)?;
        Ok(handle)
    }

    pub fn enqueue_message(&self, target: &AgentTarget, text: String) -> Result<QueuedReceipt> {
        validate_message(&text)?;
        let _lock = self.lock_existing()?;
        let mut mailbox = self.read_mailbox()?;
        self.remove_retained(&mut mailbox)?;
        let receiver = mailbox
            .receivers
            .iter_mut()
            .find(|receiver| same_conversation(&receiver.handle.target, target))
            .context("no receiving companion matches the inspected conversation")?;
        ensure!(
            receiver.accepting,
            "the receiving companion was explicitly disabled"
        );
        ensure!(
            mailbox.messages.len() < 2048
                && mailbox
                    .messages
                    .iter()
                    .filter(|message| message.receiver_id == receiver.handle.receiver_id)
                    .count()
                    < 64,
            "pending message queue is full; inspect or cancel pending messages"
        );
        receiver.next_sequence = receiver
            .next_sequence
            .checked_add(1)
            .context("message sequence overflow")?;
        let message = QueuedMessage {
            message_id: Uuid::new_v4().to_string(),
            receiver_id: receiver.handle.receiver_id.clone(),
            revision: 1,
            sequence: receiver.next_sequence,
            target: target.clone(),
            text,
            queued_at_unix: now()?,
            state: MessageState::Queued,
        };
        let mut receipt = QueuedReceipt {
            target: target.clone(),
            receiver_id: message.receiver_id.clone(),
            message_id: message.message_id.clone(),
            revision: 1,
            state: "queued",
            queued: true,
            acknowledged: false,
            receiver_online: receiver.expires_at_unix >= now()?,
            notification_error: None,
        };
        mailbox.messages.push(message);
        self.save_mailbox(&mailbox).with_context(|| {
            format!(
                "message {}/{} may be queued; inspect before retrying",
                receipt.receiver_id, receipt.message_id
            )
        })?;
        let wake = self.root.join("messages/wake");
        let notification = (|| -> Result<()> {
            ensure!(
                !self.root.join("messages").is_symlink() && !wake.is_symlink(),
                "message directories must not be symlinks"
            );
            create_state_dir(&wake)?;
            fs::write(wake.join(&receipt.receiver_id), [])?;
            Ok(())
        })();
        receipt.notification_error = notification.err().map(|error| {
            format!(
                "queued durably; wake hint failed, receiver polling remains available: {error:#}"
            )
        });
        Ok(receipt)
    }

    pub fn message(&self, receiver_id: &str, message_id: &str) -> Result<QueuedMessage> {
        let _lock = self.lock_existing()?;
        if let Some(history) = self.history(receiver_id, message_id)? {
            return Ok(history);
        }
        self.read_mailbox()?
            .messages
            .into_iter()
            .find(|message| message.receiver_id == receiver_id && message.message_id == message_id)
            .context("message not found")
    }

    pub fn receiver_poll(&self, access: &ReceiverAccess) -> Result<ReceiverPoll> {
        let receiver_id = access.receiver_id.as_str();
        let _lock = self.lock_existing()?;
        let mut mailbox = self.read_mailbox()?;
        let receiver = mailbox.receiver(access)?.clone();
        ensure!(receiver.accepting, "message receiver is disabled");
        let mut pending = Vec::new();
        for message in &mailbox.messages {
            if message.receiver_id == receiver_id && self.retained(message)?.is_none() {
                pending.push(message);
            }
        }
        pending.sort_by_key(|message| message.sequence);
        let head = pending.first().map(|message| (*message).clone());
        let time = now()?;
        if receiver.expires_at_unix.saturating_sub(time) < LEASE_SECONDS - 10 {
            mailbox
                .receivers
                .iter_mut()
                .find(|entry| entry.handle.receiver_id == receiver_id)
                .unwrap()
                .expires_at_unix = time.saturating_add(LEASE_SECONDS);
            self.save_mailbox(&mailbox)?;
        }
        Ok(ReceiverPoll {
            receiver: receiver.handle,
            head,
        })
    }

    pub fn receiver_handle(&self, access: &ReceiverAccess) -> Result<ReceiverHandle> {
        let _lock = self.lock_existing()?;
        Ok(self.read_mailbox()?.receiver(access)?.handle.clone())
    }

    pub fn claim_message(
        &self,
        access: &ReceiverAccess,
        message_id: &str,
        attempt_id: &str,
    ) -> Result<QueuedMessage> {
        let receiver_id = access.receiver_id.as_str();
        let activation = access.activation.as_str();
        id(attempt_id)?;
        let _lock = self.lock_existing()?;
        let mut mailbox = self.read_mailbox()?;
        let receiver = mailbox.receiver(access)?;
        ensure!(receiver.accepting, "message receiver is disabled");
        if let Some(history) = self.history(receiver_id, message_id)? {
            return Ok(history);
        }
        let first = mailbox
            .messages
            .iter()
            .filter(|message| message.receiver_id == receiver_id)
            .filter_map(|message| match self.retained(message) {
                Ok(None) => Some(Ok(message)),
                Ok(Some(_)) => None,
                Err(error) => Some(Err(error)),
            })
            .collect::<Result<Vec<_>>>()?
            .into_iter()
            .min_by_key(|message| message.sequence)
            .context("message not pending")?;
        ensure!(
            first.message_id == message_id,
            "an earlier message must be reconciled first"
        );
        let message = mailbox
            .messages
            .iter_mut()
            .find(|message| message.message_id == message_id)
            .context("message not found")?;
        match &message.state {
            MessageState::Queued => {
                message.state = MessageState::Uncertain {
                    attempt_id: attempt_id.into(),
                    activation: activation.into(),
                }
            }
            MessageState::Uncertain {
                attempt_id: previous,
                activation: owner,
            } if previous == attempt_id && owner == activation => return Ok(message.clone()),
            _ => anyhow::bail!(
                "message delivery is already uncertain; inspect its conversation receipt, never resend automatically"
            ),
        }
        message.revision = message
            .revision
            .checked_add(1)
            .context("message revision overflow")?;
        let claimed = message.clone();
        self.save_mailbox(&mailbox)?;
        Ok(claimed)
    }

    pub fn acknowledge_message(
        &self,
        access: &ReceiverAccess,
        message_id: &str,
        attempt_id: &str,
        entry_id: &str,
    ) -> Result<QueuedMessage> {
        let receiver_id = access.receiver_id.as_str();
        ensure!(
            !entry_id.is_empty()
                && entry_id.len() <= 128
                && !entry_id.chars().any(char::is_control),
            "invalid persisted conversation entry ID"
        );
        let _lock = self.lock_existing()?;
        let mut mailbox = self.read_mailbox()?;
        mailbox.receiver(access)?;
        if let Some(history) = self.history(receiver_id, message_id)? {
            ensure!(
                matches!(&history.state, MessageState::Delivered { attempt_id: previous, entry_id: entry, .. } if previous == attempt_id && entry == entry_id),
                "message already has a different terminal receipt"
            );
            return Ok(history);
        }
        let mut message = mailbox
            .messages
            .iter()
            .find(|message| message.receiver_id == receiver_id && message.message_id == message_id)
            .context("message not found")?
            .clone();
        ensure!(
            matches!(&message.state, MessageState::Uncertain { attempt_id: previous, .. } if previous == attempt_id),
            "message attempt changed"
        );
        message.state = MessageState::Delivered {
            attempt_id: attempt_id.into(),
            entry_id: entry_id.into(),
            at_unix: now()?,
        };
        message.revision = message
            .revision
            .checked_add(1)
            .context("message revision overflow")?;
        self.retain_terminal(&mut mailbox, message)
    }

    pub fn stop_message_receiver(&self, access: &ReceiverAccess, disable: bool) -> Result<()> {
        let receiver_id = access.receiver_id.as_str();
        let _lock = self.lock_existing()?;
        let mut mailbox = self.read_mailbox()?;
        mailbox.receiver(access)?;
        let receiver = mailbox
            .receivers
            .iter_mut()
            .find(|receiver| receiver.handle.receiver_id == receiver_id)
            .unwrap();
        receiver.expires_at_unix = 0;
        receiver.accepting = !disable;
        self.save_mailbox(&mailbox)
    }

    pub fn resolve_message(
        &self,
        receiver_id: &str,
        message_id: &str,
        revision: u64,
        observation: Option<MessageObservation>,
        note: String,
    ) -> Result<QueuedMessage> {
        ensure!(
            !note.trim().is_empty() && note.len() <= 8192 && !note.contains('\0'),
            "provide a bounded reconciliation/cancellation note"
        );
        let _lock = self.lock_existing()?;
        let mut mailbox = self.read_mailbox()?;
        ensure!(
            self.history(receiver_id, message_id)?.is_none(),
            "message is already terminal"
        );
        let mut message = mailbox
            .messages
            .iter()
            .find(|message| message.receiver_id == receiver_id && message.message_id == message_id)
            .context("message not found")?
            .clone();
        ensure!(
            message.revision == revision,
            "message revision conflict; reread and reconcile"
        );
        message.state = match observation {
            None => {
                ensure!(
                    matches!(message.state, MessageState::Queued),
                    "delivery may have begun; cancellation cannot undo it; inspect and explicitly reconcile"
                );
                MessageState::Cancelled {
                    reason: note,
                    at_unix: now()?,
                }
            }
            Some(observation) => {
                let MessageState::Uncertain { attempt_id, .. } = &message.state else {
                    anyhow::bail!("only uncertain delivery needs explicit reconciliation");
                };
                MessageState::Resolved {
                    attempt_id: attempt_id.clone(),
                    observation,
                    note,
                    at_unix: now()?,
                }
            }
        };
        message.revision = message
            .revision
            .checked_add(1)
            .context("message revision overflow")?;
        self.retain_terminal(&mut mailbox, message)
    }
}
