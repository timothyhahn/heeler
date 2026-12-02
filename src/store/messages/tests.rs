use super::*;
use serde_json::json;

fn target(session_id: &str) -> AgentTarget {
    AgentTarget {
        session: "default".into(),
        pane_id: "w1:p2".into(),
        terminal_id: "terminal-worker".into(),
        agent: "pi".into(),
        agent_session: Some(
            json!({"source":"herdr:pi", "agent":"pi", "kind":"id", "value":session_id}),
        ),
    }
}

fn register(store: &Store, session: &str) -> ReceiverHandle {
    store
        .register_message_receiver(
            target(session),
            PiIdentity {
                session_id: session.into(),
                session_file: None,
            },
        )
        .unwrap()
}

fn access(handle: &ReceiverHandle) -> ReceiverAccess {
    ReceiverAccess {
        receiver_id: handle.receiver_id.clone(),
        activation: handle.activation.clone(),
        pi_session_id: handle.identity.session_id.clone(),
    }
}

#[test]
fn ordered_messages_survive_reloads_and_keep_terminal_receipts() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().join("profile"));
    let receiver = register(&store, "pi-one");
    let first = store
        .enqueue_message(
            &target("pi-one"),
            "first --remote=literal\nfollow-up".into(),
        )
        .unwrap();
    let second = store
        .enqueue_message(&target("pi-one"), "second".into())
        .unwrap();
    assert!(first.queued && !first.acknowledged && first.receiver_online);
    let attempt = Uuid::new_v4().to_string();
    assert!(
        store
            .claim_message(&access(&receiver), &second.message_id, &attempt)
            .is_err()
    );
    let claimed = store
        .claim_message(&access(&receiver), &first.message_id, &attempt)
        .unwrap();
    assert_eq!(claimed.revision, 2);
    assert_eq!(
        store
            .claim_message(&access(&receiver), &first.message_id, &attempt)
            .unwrap(),
        claimed
    );
    assert!(
        store
            .resolve_message(
                &receiver.receiver_id,
                &first.message_id,
                2,
                None,
                "cancel".into()
            )
            .is_err()
    );
    let restarted = register(&store, "pi-one");
    assert_eq!(restarted.receiver_id, receiver.receiver_id);
    assert_ne!(restarted.activation, receiver.activation);
    assert!(store.receiver_poll(&access(&receiver)).is_err());
    assert_eq!(
        store
            .receiver_poll(&access(&restarted))
            .unwrap()
            .head
            .unwrap(),
        claimed
    );
    assert!(
        store
            .claim_message(
                &access(&restarted),
                &first.message_id,
                &Uuid::new_v4().to_string()
            )
            .is_err()
    );
    let delivered = store
        .acknowledge_message(
            &access(&restarted),
            &first.message_id,
            &attempt,
            "persisted-entry",
        )
        .unwrap();
    assert!(matches!(delivered.state, MessageState::Delivered { .. }));
    assert_eq!(
        store
            .acknowledge_message(
                &access(&restarted),
                &first.message_id,
                &attempt,
                "persisted-entry"
            )
            .unwrap(),
        delivered
    );
    let cancelled = store
        .resolve_message(
            &receiver.receiver_id,
            &second.message_id,
            1,
            None,
            "no longer needed".into(),
        )
        .unwrap();
    assert!(matches!(cancelled.state, MessageState::Cancelled { .. }));
    assert!(
        store
            .message_list(&receiver.receiver_id)
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        Store::new(directory.path().join("profile"))
            .message(&receiver.receiver_id, &first.message_id)
            .unwrap(),
        delivered
    );
    assert_eq!(delivered.text, "first --remote=literal\nfollow-up");
}

#[test]
fn replacement_conversations_do_not_adopt_old_queues_and_moves_keep_them() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().join("profile"));
    let original = register(&store, "pi-one");
    let message = store
        .enqueue_message(&target("pi-one"), "pinned".into())
        .unwrap();
    let replacement = register(&store, "pi-two");
    assert_ne!(original.receiver_id, replacement.receiver_id);
    assert!(
        store
            .receiver_poll(&access(&replacement))
            .unwrap()
            .head
            .is_none()
    );
    let mut moved = target("pi-one");
    moved.pane_id = "w2:p4".into();
    let resumed = store
        .register_message_receiver(moved, original.identity)
        .unwrap();
    assert_eq!(resumed.receiver_id, original.receiver_id);
    assert_eq!(
        store
            .receiver_poll(&access(&resumed))
            .unwrap()
            .head
            .unwrap()
            .message_id,
        message.message_id
    );
}

#[test]
fn explicit_reconciliation_does_not_reset_or_reissue_an_attempt() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().join("profile"));
    let receiver = register(&store, "pi-one");
    let message = store
        .enqueue_message(&target("pi-one"), "inspect me".into())
        .unwrap();
    let attempt = Uuid::new_v4().to_string();
    store
        .claim_message(&access(&receiver), &message.message_id, &attempt)
        .unwrap();
    assert!(
        store
            .resolve_message(
                &receiver.receiver_id,
                &message.message_id,
                1,
                Some(MessageObservation::NotDelivered),
                "inspected".into()
            )
            .is_err()
    );
    let resolved = store
        .resolve_message(
            &receiver.receiver_id,
            &message.message_id,
            2,
            Some(MessageObservation::NotDelivered),
            "inspected".into(),
        )
        .unwrap();
    assert!(
        matches!(&resolved.state, MessageState::Resolved { attempt_id, observation: MessageObservation::NotDelivered, .. } if attempt_id == &attempt)
    );
    assert_eq!(
        store
            .claim_message(
                &access(&receiver),
                &message.message_id,
                &Uuid::new_v4().to_string()
            )
            .unwrap(),
        resolved
    );
    assert!(
        store
            .resolve_message(
                &receiver.receiver_id,
                &message.message_id,
                3,
                Some(MessageObservation::Delivered),
                "rewrite".into()
            )
            .is_err()
    );
}

#[test]
fn registration_recovery_preserves_old_bindings_and_refuses_ambiguous_identity() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().join("profile"));
    let original = register(&store, "pi-one");
    store
        .stop_message_receiver(&access(&original), false)
        .unwrap();
    register(&store, "pi-two");
    assert_eq!(
        store
            .known_message_target("default", &original.identity)
            .unwrap(),
        Some(target("pi-one"))
    );
    let mut duplicate = target("pi-one");
    duplicate.terminal_id = "another-terminal".into();
    duplicate.pane_id = "w2:p4".into();
    store
        .register_message_receiver(duplicate, original.identity.clone())
        .unwrap();
    assert!(
        store
            .known_message_target("default", &original.identity)
            .is_err()
    );
}

#[test]
fn invalid_or_disabled_receivers_never_accept_messages() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().join("profile"));
    assert!(!store.has_message_receiver(&target("pi-one")).unwrap());
    assert!(!store.root.exists());
    let receiver = register(&store, "pi-one");
    for text in ["", "  ", "bad\u{1b}", "bad\0"] {
        assert!(
            store
                .enqueue_message(&target("pi-one"), text.into())
                .is_err()
        );
    }
    assert!(
        store
            .enqueue_message(&target("pi-one"), "x".repeat(32769))
            .is_err()
    );
    store
        .stop_message_receiver(&access(&receiver), true)
        .unwrap();
    assert!(
        !store
            .message_receiver(&target("pi-one"))
            .unwrap()
            .unwrap()
            .accepting
    );
    assert!(
        store
            .enqueue_message(&target("pi-one"), "disabled".into())
            .is_err()
    );
    assert!(
        store
            .register_message_receiver(target("pi-two"), receiver.identity)
            .is_err()
    );
}

#[test]
fn terminal_history_wins_after_an_incomplete_pending_index_commit() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().join("profile"));
    let receiver = register(&store, "pi-one");
    let queued = store
        .enqueue_message(&target("pi-one"), "do not repeat".into())
        .unwrap();
    let attempt = Uuid::new_v4().to_string();
    store
        .claim_message(&access(&receiver), &queued.message_id, &attempt)
        .unwrap();
    let before = fs::read(store.mailbox_path()).unwrap();
    let delivered = store
        .acknowledge_message(&access(&receiver), &queued.message_id, &attempt, "entry")
        .unwrap();
    // Simulate recovery after history commit but before pending-index replacement.
    fs::write(store.mailbox_path(), before).unwrap();
    assert_eq!(
        store
            .message(&receiver.receiver_id, &queued.message_id)
            .unwrap(),
        delivered
    );
    assert!(
        store
            .receiver_poll(&access(&receiver))
            .unwrap()
            .head
            .is_none()
    );
    assert_eq!(
        store
            .claim_message(&access(&receiver), &queued.message_id, &attempt)
            .unwrap(),
        delivered
    );
    assert!(
        store
            .message_list(&receiver.receiver_id)
            .unwrap()
            .is_empty()
    );
    store
        .enqueue_message(&target("pi-one"), "next".into())
        .unwrap();
    assert_eq!(store.message_list(&receiver.receiver_id).unwrap().len(), 1);
}

#[test]
fn corrupt_mailbox_and_history_are_never_reset_or_bypassed() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().join("profile"));
    let receiver = register(&store, "pi-one");
    let queued = store
        .enqueue_message(&target("pi-one"), "protected".into())
        .unwrap();
    fs::write(
        store
            .history_path(&receiver.receiver_id, &queued.message_id)
            .unwrap(),
        b"corrupt",
    )
    .unwrap();
    assert!(store.receiver_poll(&access(&receiver)).is_err());
    assert!(
        store
            .claim_message(
                &access(&receiver),
                &queued.message_id,
                &Uuid::new_v4().to_string()
            )
            .is_err()
    );
    assert!(
        store
            .resolve_message(
                &receiver.receiver_id,
                &queued.message_id,
                1,
                None,
                "cancel".into()
            )
            .is_err()
    );
    fs::write(store.mailbox_path(), b"corrupt").unwrap();
    assert!(store.has_message_receiver(&target("pi-one")).is_err());
    assert!(register_error(&store).is_err());
    assert_eq!(fs::read(store.mailbox_path()).unwrap(), b"corrupt");
}

fn register_error(store: &Store) -> Result<ReceiverHandle> {
    store.register_message_receiver(
        target("pi-one"),
        PiIdentity {
            session_id: "pi-one".into(),
            session_file: None,
        },
    )
}
