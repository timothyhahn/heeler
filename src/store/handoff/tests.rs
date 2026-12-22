use super::*;
use crate::assignment::Delivery;
use crate::handoff::Report;
use crate::memory::WorkstreamChange;
use serde_json::json;

fn prepared(id: &str) -> Assignment {
    serde_json::from_value(json!({
        "id": id, "role": "implementation",
        "target": {
            "session": "default", "pane_id": "w1:p1", "terminal_id": "term_test",
            "agent": "pi", "agent_session": null
        },
        "brief": "Implement the fixture without changing existing work.",
        "constraints": [], "acceptance_criteria": ["Report the actual check."],
        "delivery": "prepared", "outcome": null
    }))
    .unwrap()
}

fn work() -> Workstream {
    serde_json::from_value(json!({
        "id": "work", "title": "Work", "purpose": "Coordinate a bounded task.",
        "status": "active", "next_action": null, "blocker": null,
        "locations": [], "assignments": [prepared("task")]
    }))
    .unwrap()
}

fn report() -> Report {
    Report {
        summary: "Implemented and checked the fixture.".into(),
        text: "The old file is intact. The new file contains the requested fixture.".into(),
        artifacts: vec!["fixture.txt".into()],
    }
}

struct Fixture {
    directory: tempfile::TempDir,
    store: Store,
}

impl Fixture {
    fn new(submitted: bool) -> Self {
        let directory = tempfile::tempdir().unwrap();
        let store = Store::new(directory.path().to_owned());
        let record = store.save_external(work(), 0).unwrap();
        if submitted {
            let mut work = record.workstream;
            work.assignments[0].delivery = Delivery::Submitted;
            store.save(work, record.revision).unwrap();
        }
        Self { directory, store }
    }

    fn get(&self, id: &str) -> AssignmentView {
        self.store.assignment("work", id).unwrap()
    }

    fn change_at(
        &self,
        id: &str,
        revision: u64,
        change: AssignmentChange,
    ) -> Result<AssignmentView> {
        self.store.update_assignment(
            "work",
            id,
            revision,
            self.get(id).assignment.binding.as_deref(),
            change,
        )
    }

    fn change(&self, id: &str, change: AssignmentChange) -> AssignmentView {
        self.change_at(id, self.get(id).record_revision, change)
            .unwrap()
    }

    fn archive(&self, id: &str) -> Record {
        let view = self.get(id);
        self.store
            .archive_assignment(
                "work",
                id,
                view.record_revision,
                view.assignment.binding.as_deref(),
            )
            .unwrap()
    }

    fn bytes(&self) -> Vec<u8> {
        fs::read(self.directory.path().join("workstreams.json")).unwrap()
    }
}

#[test]
fn dialogue_report_and_acceptance_survive_restart_and_archive() {
    let f = Fixture::new(true);
    f.change(
        "task",
        AssignmentChange::Question {
            id: "scope".into(),
            text: "Preserve the existing file?".into(),
        },
    );
    assert_eq!(
        f.store.attention(Audience::Lead, None, None).unwrap().items[0].kind,
        "question"
    );
    let resumed = Store::new(f.directory.path().to_owned());
    let recovered = resumed.assignment("work", "task").unwrap();
    assert_eq!(
        recovered.assignment.interaction.questions[0].text,
        "Preserve the existing file?"
    );
    f.change(
        "task",
        AssignmentChange::Answer {
            question_id: "scope".into(),
            text: "Yes. Add a separate fixture.".into(),
        },
    );
    assert_eq!(
        resumed
            .attention(Audience::Worker, Some("work"), Some("task"))
            .unwrap()
            .items[0]
            .kind,
        "answer"
    );
    f.change("task", AssignmentChange::Report { report: report() });
    assert_eq!(
        resumed.attention(Audience::Lead, None, None).unwrap().items[0].kind,
        "report"
    );
    let finished = f.change(
        "task",
        AssignmentChange::Finish {
            note: "Inspected the diff and accepted the check.".into(),
        },
    );
    assert!(
        resumed
            .attention(Audience::Lead, None, None)
            .unwrap()
            .items
            .is_empty()
    );
    f.archive("task");
    assert!(
        resumed
            .get("work")
            .unwrap()
            .workstream
            .assignments
            .is_empty()
    );
    let archived = resumed.assignment("work", "task").unwrap();
    assert!(archived.archived);
    assert_eq!(archived.assignment, finished.assignment);
    assert_eq!(
        resumed
            .attention(Audience::Worker, Some("work"), Some("task"))
            .unwrap()
            .items[0]
            .kind,
        "finished"
    );
}

#[test]
fn whole_record_updates_cannot_reset_or_remove_handoffs() {
    let f = Fixture::new(true);
    let record = f.store.get("work").unwrap();
    let original = f.bytes();
    let mut cleared = record.workstream.clone();
    cleared.assignments.clear();
    assert!(
        f.store
            .save_external(cleared, record.revision)
            .unwrap_err()
            .to_string()
            .contains("cannot remove or rewrite")
    );
    let mut reset = record.workstream.clone();
    reset.assignments[0].delivery = Delivery::Prepared;
    assert!(f.store.save_external(reset, record.revision).is_err());
    assert_eq!(f.bytes(), original);
    let mut renamed = record.workstream;
    renamed.title = "A clearer title".into();
    f.store.save_external(renamed, record.revision).unwrap();
}

#[test]
fn matching_slugs_in_another_profile_are_not_the_same_handoff() {
    let first = Fixture::new(true);
    let second = Fixture::new(true);
    let binding = first.get("task").assignment.binding;
    assert_ne!(binding, second.get("task").assignment.binding);
    let original = second.bytes();
    let error = second
        .store
        .update_assignment(
            "work",
            "task",
            second.get("task").record_revision,
            binding.as_deref(),
            AssignmentChange::Question {
                id: "scope".into(),
                text: "Wrong profile".into(),
            },
        )
        .unwrap_err();
    assert!(error.to_string().contains("binding mismatch"));
    assert_eq!(second.bytes(), original);
}

#[test]
fn publication_is_revision_checked_and_never_overwrites_answers_or_reports() {
    let f = Fixture::new(true);
    let before = f.get("task");
    let asked = f.change(
        "task",
        AssignmentChange::Question {
            id: "scope".into(),
            text: "Which fixture?".into(),
        },
    );
    assert!(
        f.change_at(
            "task",
            before.record_revision,
            AssignmentChange::Answer {
                question_id: "scope".into(),
                text: "Stale answer".into()
            }
        )
        .is_err()
    );
    assert!(
        f.change_at(
            "task",
            asked.record_revision,
            AssignmentChange::Question {
                id: "scope".into(),
                text: "Duplicate question".into()
            }
        )
        .is_err()
    );
    f.change("task", AssignmentChange::Report { report: report() });
    assert!(
        f.change_at(
            "task",
            f.get("task").record_revision,
            AssignmentChange::Finish {
                note: "Cannot finish with an unanswered question.".into()
            }
        )
        .is_err()
    );
    f.change(
        "task",
        AssignmentChange::Answer {
            question_id: "scope".into(),
            text: "The new fixture.".into(),
        },
    );
    let original = f.bytes();
    for change in [
        AssignmentChange::Answer {
            question_id: "scope".into(),
            text: "Overwrite".into(),
        },
        AssignmentChange::Report { report: report() },
    ] {
        assert!(
            f.change_at("task", f.get("task").record_revision, change)
                .is_err()
        );
    }
    assert_eq!(f.bytes(), original);
}

#[test]
fn archival_frees_slots_beyond_sixteen_without_reusing_ids() {
    let f = Fixture::new(false);
    f.change(
        "task",
        AssignmentChange::Cancel {
            reason: "Not needed.".into(),
        },
    );
    f.archive("task");
    for index in 0..20 {
        let id = format!("task-{index:02}");
        let revision = f.store.get("work").unwrap().revision;
        f.store
            .update(
                "work",
                revision,
                WorkstreamChange::AppendAssignments {
                    assignments: vec![prepared(&id)],
                },
            )
            .unwrap();
        f.change(
            &id,
            AssignmentChange::Cancel {
                reason: "No longer needed; no worker was started.".into(),
            },
        );
        f.archive(&id);
    }
    assert_eq!(f.store.assignment_list("work", 0, 100).unwrap().len(), 21);
    assert_eq!(
        f.store.assignment_list("work", 16, 5).unwrap()[0].assignment_id,
        "task-15"
    );
    let revision = f.store.get("work").unwrap().revision;
    assert!(
        f.store
            .update(
                "work",
                revision,
                WorkstreamChange::AppendAssignments {
                    assignments: vec![prepared("task-00")]
                }
            )
            .unwrap_err()
            .to_string()
            .contains("archived")
    );
    assert!(f.get("task-00").archived);
}

#[test]
fn cancellation_remains_visible_after_archival() {
    let f = Fixture::new(true);
    f.change(
        "task",
        AssignmentChange::Cancel {
            reason: "Human withdrew this task. A running turn is not interrupted.".into(),
        },
    );
    f.archive("task");
    let worker = f
        .store
        .attention(Audience::Worker, Some("work"), Some("task"))
        .unwrap();
    assert_eq!(worker.items[0].kind, "cancelled");
    assert!(worker.untrusted);
    assert!(
        f.store
            .attention(Audience::Lead, None, None)
            .unwrap()
            .items
            .is_empty()
    );
}

#[test]
fn attention_cursors_ignore_bookkeeping_but_advance_for_interactions() {
    let f = Fixture::new(true);
    let before = f
        .store
        .attention(Audience::Lead, None, None)
        .unwrap()
        .revision;
    let record = f.store.get("work").unwrap();
    let notes: WorkstreamChange = serde_json::from_value(json!({
        "type": "notes", "next_action": {"type": "set", "value": "Inspect the fixture"}
    }))
    .unwrap();
    f.store.update("work", record.revision, notes).unwrap();
    assert_eq!(
        f.store
            .attention(Audience::Lead, None, None)
            .unwrap()
            .revision,
        before
    );
    f.change(
        "task",
        AssignmentChange::Question {
            id: "scope".into(),
            text: "Which fixture?".into(),
        },
    );
    assert!(
        f.store
            .attention(Audience::Lead, None, None)
            .unwrap()
            .revision
            > before
    );
    assert_eq!(
        f.store
            .attention(Audience::Worker, Some("work"), Some("task"))
            .unwrap()
            .revision,
        1
    );
}

#[test]
fn multi_workstream_attention_filters_concurrent_publications_from_one_store() {
    let directory = tempfile::tempdir().unwrap();
    let store = Store::new(directory.path().to_owned());
    let fixtures = [("a1", "w1:p1"), ("a2", "w1:p2"), ("b1", "w2:p1")];
    for (id, pane) in fixtures {
        let mut work = work();
        work.id = id.into();
        work.assignments[0].target.pane_id = pane.into();
        let record = store.save_external(work, 0).unwrap();
        let mut work = record.workstream;
        work.assignments[0].delivery = Delivery::Submitted;
        store.save(work, record.revision).unwrap();
    }
    let ids = |filter: &[&str]| {
        let mut items: Vec<_> = store
            .attention_existing(Audience::Lead, filter, None)
            .unwrap()
            .items
            .into_iter()
            .map(|item| (item.workstream_id, item.kind))
            .collect();
        items.sort();
        items
    };
    assert!(ids(&["a1", "a2"]).is_empty());
    std::thread::scope(|threads| {
        for (id, _) in fixtures {
            let store = &store;
            threads.spawn(move || {
                let view = store.assignment(id, "task").unwrap();
                let change = if id == "a2" {
                    AssignmentChange::Report { report: report() }
                } else {
                    AssignmentChange::Question {
                        id: "scope".into(),
                        text: "Does the fixture need another check?".into(),
                    }
                };
                store
                    .update_assignment(
                        id,
                        "task",
                        view.record_revision,
                        view.assignment.binding.as_deref(),
                        change,
                    )
                    .unwrap();
            });
        }
    });
    let a = vec![("a1".into(), "question"), ("a2".into(), "report")];
    let b = vec![("b1".into(), "question")];
    assert_eq!(ids(&["a2", "a1", "a1"]), a);
    assert_eq!(ids(&["b1"]), b);
    assert_eq!(ids(&[]), [a, b].concat());
    for audience in [Audience::Lead, Audience::Worker] {
        assert!(
            store
                .attention_existing(audience, &["a1", "b1"], Some("task"))
                .is_err()
        );
    }
}

#[test]
fn notification_reads_do_not_initialize_a_mistyped_profile() {
    let directory = tempfile::tempdir().unwrap();
    let path = directory.path().join("not-a-profile");
    let store = Store::new(path.clone());
    assert!(store.attention_existing(Audience::Lead, &[], None).is_err());
    assert!(!path.exists());
    store.list().unwrap();
    assert!(
        store
            .attention_existing(Audience::Lead, &[], None)
            .unwrap()
            .items
            .is_empty()
    );
    assert!(!path.join("workstreams.json").exists());
}

#[test]
fn each_answer_has_its_own_identity_for_worker_recovery() {
    let f = Fixture::new(true);
    for id in ["first", "second"] {
        f.change(
            "task",
            AssignmentChange::Question {
                id: id.into(),
                text: "Clarify this step.".into(),
            },
        );
        f.change(
            "task",
            AssignmentChange::Answer {
                question_id: id.into(),
                text: "Use the fixture.".into(),
            },
        );
    }
    let attention = f
        .store
        .attention(Audience::Worker, Some("work"), Some("task"))
        .unwrap();
    let ids: Vec<_> = attention
        .items
        .iter()
        .map(|item| item.question_id.as_deref())
        .collect();
    assert_eq!(ids, vec![Some("first"), Some("second")]);
}

#[test]
fn every_valid_dialogue_can_be_archived_even_when_json_escaping_expands_it() {
    use crate::handoff::{Question, Resolution};
    let f = Fixture::new(true);
    let mut record = f.store.get("work").unwrap();
    let interaction = &mut record.workstream.assignments[0].interaction;
    interaction.questions = (0..32)
        .map(|index| Question {
            id: format!("question-{index}"),
            text: "\u{1}".repeat(8192),
            answer: Some("\u{1}".repeat(8192)),
        })
        .collect();
    interaction.report = Some(Report {
        summary: "\u{1}".repeat(2048),
        text: "\u{1}".repeat(65_536),
        artifacts: vec!["\u{1}".repeat(4096); 16],
    });
    interaction.resolution = Some(Resolution::Finished {
        note: "Accepted the escaped-content fixture.".into(),
    });
    interaction.revision = 66;
    let saved = f.store.save(record.workstream, record.revision).unwrap();
    f.archive("task");
    assert_eq!(f.get("task").assignment, saved.workstream.assignments[0]);
    let archive = fs::read_dir(f.directory.path().join("archive"))
        .unwrap()
        .next()
        .unwrap()
        .unwrap()
        .path();
    assert!(fs::metadata(archive).unwrap().len() > 1024 * 1024);
}

#[test]
fn missing_archive_is_an_explicit_error_not_silently_lost_history() {
    let f = Fixture::new(false);
    f.change(
        "task",
        AssignmentChange::Cancel {
            reason: "Cancelled.".into(),
        },
    );
    f.archive("task");
    let entry = f.store.read_locked().unwrap().archives.remove(0);
    fs::remove_file(f.directory.path().join("archive").join(entry.file_name)).unwrap();
    assert!(f.store.assignment("work", "task").is_err());
    assert_eq!(f.store.assignment_list("work", 0, 100).unwrap().len(), 1);
    assert_eq!(f.store.list().unwrap().len(), 1);
}
