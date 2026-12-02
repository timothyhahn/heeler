mod handoff;
mod messages;

pub use messages::ReceiverPoll;

pub use handoff::{AssignmentListing, AssignmentView};

use crate::memory::WorkstreamChange;
use crate::model::{Record, Workstream, validate_id};
use anyhow::{Context, Result, ensure};
use fs2::FileExt;
use serde::{Deserialize, Serialize};
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const MAX_BYTES: u64 = 16 * 1024 * 1024;
const LOCK_TIMEOUT: Duration = Duration::from_secs(1);
const LOCK_RETRY_INTERVAL: Duration = Duration::from_millis(10);

#[derive(Debug, Clone)]
pub struct Store {
    root: PathBuf,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Document {
    version: u32,
    #[serde(default)]
    revision: u64,
    records: Vec<Record>,
    #[serde(default)]
    archives: Vec<ArchiveRef>,
    #[serde(skip)]
    legacy_bytes: Option<Vec<u8>>,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ArchiveRef {
    workstream_id: String,
    assignment_id: String,
    file_name: String,
}

impl Default for Document {
    fn default() -> Self {
        Self {
            version: 3,
            revision: 0,
            records: Vec::new(),
            archives: Vec::new(),
            legacy_bytes: None,
        }
    }
}

impl Store {
    pub fn new(root: PathBuf) -> Self {
        Self { root }
    }

    fn lock(&self) -> Result<File> {
        self.lock_mode(true)
    }

    fn lock_existing(&self) -> Result<File> {
        self.lock_mode(false)
    }

    fn lock_mode(&self, create: bool) -> Result<File> {
        if create {
            create_state_dir(&self.root)?;
        }
        let mut options = OpenOptions::new();
        options
            .read(true)
            .write(true)
            .create(create)
            .truncate(false);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let file = options
            .open(self.root.join("workstreams.lock"))
            .context("could not open workstream store lock")?;
        let deadline = Instant::now() + LOCK_TIMEOUT;
        loop {
            match FileExt::try_lock_exclusive(&file) {
                Ok(()) => return Ok(file),
                Err(error)
                    if error.raw_os_error() == fs2::lock_contended_error().raw_os_error()
                        || error.kind() == std::io::ErrorKind::Interrupted => {}
                Err(error) => return Err(error).context("could not lock workstream store"),
            }
            let remaining = deadline.saturating_duration_since(Instant::now());
            ensure!(
                !remaining.is_zero(),
                "workstream store is busy: lock acquisition timed out after 1 second; retry later"
            );
            std::thread::sleep(remaining.min(LOCK_RETRY_INTERVAL));
        }
    }

    fn read_locked(&self) -> Result<Document> {
        let file = match File::open(self.root.join("workstreams.json")) {
            Ok(file) => file,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                return Ok(Document::default());
            }
            Err(error) => return Err(error.into()),
        };
        let mut bytes = Vec::new();
        file.take(MAX_BYTES + 1).read_to_end(&mut bytes)?;
        ensure!(
            bytes.len() as u64 <= MAX_BYTES,
            "workstream store exceeds size limit"
        );
        let mut document: Document = serde_json::from_slice(&bytes)
            .context("invalid workstream store; original left untouched")?;
        ensure!(
            matches!(document.version, 1..=3),
            "unsupported workstream store version {}",
            document.version
        );
        let mut ids = std::collections::HashSet::new();
        for record in &document.records {
            record.workstream.validate()?;
            ensure!(
                record.revision > 0 && ids.insert(&record.workstream.id),
                "invalid or duplicate workstream record"
            );
        }
        document.validate_archives()?;
        if document.version < 3 {
            document.legacy_bytes = Some(bytes);
        }
        Ok(document)
    }

    pub fn list(&self) -> Result<Vec<Record>> {
        let _lock = self.lock()?;
        Ok(self.read_locked()?.records)
    }

    pub fn get(&self, workstream_id: &str) -> Result<Record> {
        validate_id(workstream_id)?;
        let _lock = self.lock()?;
        self.read_locked()?
            .records
            .into_iter()
            .find(|record| record.workstream.id == workstream_id)
            .context("workstream not found")
    }

    /// Read, validate and replace under the same lock. No partial batch writes or retries.
    pub fn update(
        &self,
        workstream_id: &str,
        expected_revision: u64,
        change: WorkstreamChange,
    ) -> Result<Record> {
        validate_id(workstream_id)?;
        ensure!(
            expected_revision > 0,
            "updates require a current nonzero revision"
        );
        let _lock = self.lock()?;
        let document = self.read_locked()?;
        let current = document
            .records
            .iter()
            .find(|record| record.workstream.id == workstream_id)
            .context("workstream not found")?;
        ensure!(
            current.revision == expected_revision,
            "revision conflict; reread and reconcile"
        );
        let mut workstream = current.workstream.clone();
        change.apply(&mut workstream)?;
        ensure!(workstream != current.workstream, "change has no effect");
        self.save_locked(document, workstream, expected_revision)
    }

    /// Replace a whole workstream using optimistic concurrency. Zero means create-only.
    pub fn save(&self, workstream: Workstream, expected_revision: u64) -> Result<Record> {
        workstream.validate()?;
        let _lock = self.lock()?;
        self.save_locked(self.read_locked()?, workstream, expected_revision)
    }

    fn save_locked(
        &self,
        mut document: Document,
        mut workstream: Workstream,
        expected_revision: u64,
    ) -> Result<Record> {
        workstream.validate()?;
        document.check_active_ids(&workstream)?;
        let position = document
            .records
            .iter()
            .position(|record| record.workstream.id == workstream.id);
        let actual = position.map_or(0, |index| document.records[index].revision);
        ensure!(
            actual == expected_revision,
            "revision conflict: expected {expected_revision}, found {actual}; reread and reconcile"
        );
        let previous = position.map(|index| &document.records[index].workstream);
        let attention_changed = prepare_handoffs(previous, &mut workstream)?;
        let record = Record {
            revision: actual.checked_add(1).context("revision overflow")?,
            updated_at_unix: SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs(),
            workstream,
        };
        if let Some(index) = position {
            document.records[index] = record.clone();
        } else {
            document.records.push(record.clone());
        }
        ensure!(document.records.len() <= 256, "workstream limit reached");
        document
            .records
            .sort_by(|a, b| a.workstream.id.cmp(&b.workstream.id));
        document.version = 3;
        if attention_changed {
            document.revision = document
                .revision
                .checked_add(1)
                .context("attention revision overflow")?;
        }
        document.validate_archives()?;
        self.persist_document(document)?;
        Ok(record)
    }

    fn persist_document(&self, mut document: Document) -> Result<()> {
        let bytes = serde_json::to_vec_pretty(&document)?;
        ensure!(
            bytes.len() as u64 <= MAX_BYTES,
            "workstream store exceeds size limit"
        );
        if let Some(legacy) = document.legacy_bytes.take() {
            self.backup_legacy(&legacy)?;
        }
        let mut temporary = tempfile::NamedTempFile::new_in(&self.root)?;
        temporary.write_all(&bytes)?;
        temporary.as_file().sync_all()?;
        temporary.persist(self.root.join("workstreams.json"))?;
        sync_directory(&self.root)
            .context("notes were replaced but directory sync failed; reread before retrying")
    }

    fn backup_legacy(&self, bytes: &[u8]) -> Result<()> {
        let directory = self.root.join("backups");
        ensure!(
            !directory.is_symlink(),
            "managed backup directory must not be a symlink"
        );
        create_state_dir(&directory)?;
        let mut backup = tempfile::Builder::new()
            .prefix("before-v3-")
            .suffix(".json")
            .tempfile_in(&directory)?;
        backup.write_all(bytes)?;
        backup.as_file().sync_all()?;
        backup.keep()?;
        sync_directory(&directory).context("legacy backup retained but directory sync failed")
    }
}

fn prepare_handoffs(previous: Option<&Workstream>, workstream: &mut Workstream) -> Result<bool> {
    let old = previous
        .map(|work| work.assignments.as_slice())
        .unwrap_or_default();
    for assignment in &mut workstream.assignments {
        if let Some(existing) = old.iter().find(|existing| existing.id == assignment.id) {
            ensure!(
                assignment.binding == existing.binding,
                "handoff binding cannot be rewritten"
            );
        } else {
            ensure!(
                assignment.binding.is_none(),
                "Heeler assigns bindings for new handoffs; omit the binding on creation"
            );
            assignment.binding = Some(format!("handoff-{}", uuid::Uuid::new_v4()));
        }
    }
    Ok(workstream.assignments.iter().any(|assignment| {
        old.iter()
            .find(|previous| previous.id == assignment.id)
            .map_or(!assignment.interaction.is_empty(), |previous| {
                previous.interaction != assignment.interaction
            })
    }) || old.iter().any(|previous| {
        !previous.interaction.is_empty()
            && !workstream
                .assignments
                .iter()
                .any(|assignment| assignment.id == previous.id)
    }))
}

fn create_state_dir(path: &Path) -> Result<()> {
    initialize_state_dir(path, sync_directory)
}

fn initialize_state_dir(path: &Path, sync: impl FnMut(&Path) -> Result<()>) -> Result<()> {
    ensure_state_dir(path)?;
    #[cfg(unix)]
    {
        // Existence does not prove a previous/concurrent creator completed its barriers.
        // Resolve relative paths and symlink routes, then persist every actual ancestor link.
        let resolved = fs::canonicalize(path)?;
        let mut sync = sync;
        for parent in resolved.ancestors().skip(1) {
            sync(parent)?;
        }
    }
    #[cfg(not(unix))]
    let _ = sync;
    Ok(())
}

fn ensure_state_dir(path: &Path) -> Result<()> {
    match fs::metadata(path) {
        Ok(metadata) => {
            ensure!(metadata.is_dir(), "state path is not a directory");
            return Ok(());
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {}
        Err(error) => return Err(error.into()),
    }
    let parent = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    ensure_state_dir(parent)?;
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    match builder.create(path) {
        Ok(()) => {}
        Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists && path.is_dir() => {}
        Err(error) => return Err(error.into()),
    }
    Ok(())
}

fn sync_directory(path: &Path) -> Result<()> {
    #[cfg(unix)]
    File::open(path)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = path; // Directory flushing needs a platform-specific implementation.
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::Status;

    fn sample() -> Workstream {
        Workstream {
            id: "release".into(),
            title: "Release".into(),
            purpose: String::new(),
            status: Status::Planned,
            next_action: None,
            blocker: None,
            locations: vec![],
            assignments: vec![],
        }
    }

    fn change(value: serde_json::Value) -> WorkstreamChange {
        serde_json::from_value(value).unwrap()
    }

    fn assignment(id: &str) -> crate::assignment::Assignment {
        serde_json::from_value(serde_json::json!({
            "id": id, "role": "review",
            "target": {"session": "default", "pane_id": "w1:p1", "terminal_id": "term_test", "agent": "pi", "agent_session": null},
            "brief": "Historical brief", "constraints": ["Preserve this"],
            "acceptance_criteria": ["Report findings"],
            "report_path": std::env::temp_dir().join("synthetic-review.md"),
            "delivery": "prepared", "outcome": null,
        })).unwrap()
    }

    #[cfg(unix)]
    #[test]
    fn directory_initialization_retries_all_ancestor_links_after_sync_failure() {
        for failed_depth in 0..3 {
            let dir = tempfile::tempdir().unwrap();
            let root = dir.path().join("new/nested/state");
            let mut attempted = Vec::new();
            let error = initialize_state_dir(&root, |parent| {
                attempted.push(parent.to_owned());
                if attempted.len() == failed_depth + 1 {
                    return Err(std::io::Error::other("injected parent sync failure").into());
                }
                sync_directory(parent)
            })
            .unwrap_err();
            assert!(error.to_string().contains("injected parent sync"));
            assert!(root.is_dir());
            assert!(!root.join("workstreams.json").exists());
            let expected: Vec<_> = root
                .canonicalize()
                .unwrap()
                .ancestors()
                .skip(1)
                .map(Path::to_owned)
                .collect();
            let mut retried = Vec::new();
            initialize_state_dir(&root, |parent| {
                sync_directory(parent)?;
                retried.push(parent.to_owned());
                Ok(())
            })
            .unwrap();
            assert_eq!(retried, expected);
            assert!(retried.contains(attempted.last().unwrap()));
            let store = Store::new(root);
            assert_eq!(store.save(sample(), 0).unwrap().revision, 1);
        }
    }

    #[cfg(unix)]
    #[test]
    fn overlapping_initializers_establish_their_own_ancestor_barriers() {
        use std::sync::mpsc;
        let dir = tempfile::tempdir().unwrap();
        let first = dir.path().join("shared/left/state");
        let second = dir.path().join("shared/right/state");
        let (entered, waiting) = mpsc::channel();
        let (release, gate) = mpsc::channel();
        let creator = std::thread::spawn(move || {
            let mut paused = false;
            initialize_state_dir(&first, |parent| {
                if !paused {
                    paused = true;
                    entered.send(()).unwrap();
                    gate.recv().unwrap();
                    return Err(std::io::Error::other("other creator failed its barrier").into());
                }
                sync_directory(parent)
            })
        });
        waiting.recv_timeout(Duration::from_secs(5)).unwrap();
        let mut synced = Vec::new();
        let result = initialize_state_dir(&second, |parent| {
            sync_directory(parent)?;
            synced.push(parent.to_owned());
            Ok(())
        });
        release.send(()).unwrap();
        assert!(creator.join().unwrap().is_err());
        result.unwrap();
        let resolved = second.canonicalize().unwrap();
        assert_eq!(
            synced,
            resolved
                .ancestors()
                .skip(1)
                .map(Path::to_owned)
                .collect::<Vec<_>>()
        );
        assert!(synced.contains(&dir.path().canonicalize().unwrap().join("shared")));
        assert!(synced.contains(&dir.path().canonicalize().unwrap()));
        assert_eq!(Store::new(second).save(sample(), 0).unwrap().revision, 1);
    }

    #[cfg(unix)]
    #[test]
    fn relative_and_symlink_initialization_flush_resolved_links_without_chmod() {
        use std::os::unix::fs::{PermissionsExt, symlink};
        let cwd = std::env::current_dir().unwrap();
        let dir = tempfile::tempdir_in(&cwd).unwrap();
        let existing = dir.path().join("existing");
        fs::create_dir(&existing).unwrap();
        fs::set_permissions(&existing, fs::Permissions::from_mode(0o750)).unwrap();
        symlink(&existing, dir.path().join("alias")).unwrap();
        let relative = dir
            .path()
            .strip_prefix(&cwd)
            .unwrap()
            .join("alias/new/state");
        let mut synced = Vec::new();
        initialize_state_dir(&relative, |parent| {
            sync_directory(parent)?;
            synced.push(parent.to_owned());
            Ok(())
        })
        .unwrap();
        let resolved = relative.canonicalize().unwrap();
        assert_eq!(
            synced,
            resolved
                .ancestors()
                .skip(1)
                .map(Path::to_owned)
                .collect::<Vec<_>>()
        );
        assert_eq!(
            fs::metadata(&existing).unwrap().permissions().mode() & 0o777,
            0o750
        );
        assert_eq!(
            fs::metadata(&relative).unwrap().permissions().mode() & 0o777,
            0o700
        );
        assert!(
            fs::symlink_metadata(dir.path().join("alias"))
                .unwrap()
                .is_symlink()
        );
        let file = dir.path().join("not-a-directory");
        fs::write(&file, "keep").unwrap();
        initialize_state_dir(&file, |_| {
            panic!("invalid path must not start synchronization")
        })
        .unwrap_err();
        assert_eq!(fs::read_to_string(file).unwrap(), "keep");
    }

    #[test]
    fn historical_assignment_reads_do_not_depend_on_live_rendered_limits_or_controls() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let mut work = sample();
        let mut history = assignment("history");
        history.brief = "Historical raw text\u{1b}[201~\u{3}".into();
        history.constraints = vec!["x".repeat(1024); 16];
        history.acceptance_criteria = vec!["y".repeat(1024); 16];
        history.delivery = crate::assignment::Delivery::Submitted;
        history.outcome = Some("Raw claim\0\u{1b}".into());
        assert!(history.prompt().len() > 32_768);
        work.assignments.push(history.clone());
        let saved = store.save(work, 0).unwrap();
        history.binding = saved.workstream.assignments[0].binding.clone();
        let before = fs::read(dir.path().join("workstreams.json")).unwrap();
        assert_eq!(
            store.get("release").unwrap().workstream.assignments,
            vec![history]
        );
        assert_eq!(store.list().unwrap().len(), 1);
        assert_eq!(
            fs::read(dir.path().join("workstreams.json")).unwrap(),
            before
        );
    }

    #[test]
    fn focused_changes_preserve_history_and_unrelated_fields() {
        use crate::assignment::Delivery;
        use serde_json::json;
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let mut work = sample();
        work.next_action = Some("Keep this action".into());
        work.blocker = Some("Needs input".into());
        work.purpose = "Keep this purpose".into();
        work.assignments = vec![assignment("one"), assignment("two"), assignment("three")];
        work.assignments[0].delivery = Delivery::Submitted;
        work.assignments[1].delivery = Delivery::Uncertain;
        work.assignments[1].outcome = Some("Old outcome".into());
        let mut work = store.save(work, 0).unwrap().workstream;
        let updated = store
            .update(
                "release",
                1,
                change(json!({"type": "notes", "status": "paused", "blocker": {"type": "clear"}})),
            )
            .unwrap();
        work.status = Status::Paused;
        work.blocker = None;
        assert_eq!(updated.workstream, work);
        assert_eq!(updated.revision, 2);
        let mut additions = vec![
            assignment("new-one"),
            assignment("new-two"),
            assignment("new-three"),
        ];
        let updated = store
            .update(
                "release",
                2,
                change(json!({"type": "append_assignments", "assignments": additions})),
            )
            .unwrap();
        for added in &mut additions {
            added.binding = updated
                .workstream
                .assignments
                .iter()
                .find(|canonical| canonical.id == added.id)
                .unwrap()
                .binding
                .clone();
            assert!(added.binding.is_some());
        }
        work.assignments.extend(additions);
        assert_eq!(updated.workstream, work);
        let updated = store.update("release", 3, change(json!({"type": "outcomes", "outcomes": [
            {"assignment_id": "one", "outcome": {"type": "set", "value": "Reviewed one"}},
            {"assignment_id": "two", "outcome": {"type": "clear"}},
            {"assignment_id": "three", "outcome": {"type": "set", "value": "Reviewed three"}}
        ]}))).unwrap();
        work.assignments[0].outcome = Some("Reviewed one".into());
        work.assignments[1].outcome = None;
        work.assignments[2].outcome = Some("Reviewed three".into());
        assert_eq!(updated.workstream, work);
        let updated = store.update("release", 4, change(json!({"type": "notes", "next_action": {"type": "set", "value": "Inspect reports"}}))).unwrap();
        work.next_action = Some("Inspect reports".into());
        assert_eq!(updated.workstream, work);
        assert_eq!(updated.revision, 5);
        let bytes = fs::read(dir.path().join("workstreams.json")).unwrap();
        assert_eq!(store.get("release").unwrap().workstream, work);
        assert_eq!(
            fs::read(dir.path().join("workstreams.json")).unwrap(),
            bytes
        );
        assert!(
            store
                .get("missing")
                .unwrap_err()
                .to_string()
                .contains("not found")
        );
        assert!(store.get("../bad").is_err());
    }

    #[test]
    fn invalid_batches_conflicts_and_no_effect_changes_never_write() {
        use serde_json::json;
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let mut work = sample();
        work.assignments.push(assignment("old"));
        store.save(work, 0).unwrap();
        let original = fs::read(dir.path().join("workstreams.json")).unwrap();
        let mut submitted = assignment("new");
        submitted.delivery = crate::assignment::Delivery::Submitted;
        let mut uncertain = submitted.clone();
        uncertain.delivery = crate::assignment::Delivery::Uncertain;
        let mut has_outcome = assignment("new");
        has_outcome.outcome = Some("Premature outcome".into());
        let mut unsafe_target = assignment("new");
        unsafe_target.target.pane_id = "retired-workspace:p1".into();
        for request in [
            json!({"type": "notes"}),
            json!({"type": "notes", "status": "planned"}),
            json!({"type": "notes", "blocker": {"type": "clear"}}),
            json!({"type": "notes", "status": "active", "next_action": {"type": "set", "value": "a".repeat(4097)}}),
            json!({"type": "notes", "blocker": {"type": "set", "value": " "}}),
            json!({"type": "notes", "blocker": {"type": "set", "value": "bad\0text"}}),
            json!({"type": "append_assignments", "assignments": []}),
            json!({"type": "append_assignments", "assignments": vec![assignment("new"); 5]}),
            json!({"type": "append_assignments", "assignments": [assignment("new"), assignment("old")]}),
            json!({"type": "append_assignments", "assignments": [assignment("new"), assignment("new")]}),
            json!({"type": "append_assignments", "assignments": [submitted]}),
            json!({"type": "append_assignments", "assignments": [uncertain]}),
            json!({"type": "append_assignments", "assignments": [has_outcome]}),
            json!({"type": "append_assignments", "assignments": [unsafe_target]}),
            json!({"type": "outcomes", "outcomes": []}),
            json!({"type": "outcomes", "outcomes": vec![json!({"assignment_id": "old", "outcome": {"type": "clear"}}); 5]}),
            json!({"type": "outcomes", "outcomes": [
                {"assignment_id": "old", "outcome": {"type": "set", "value": "First"}},
                {"assignment_id": "old", "outcome": {"type": "clear"}}]}),
            json!({"type": "outcomes", "outcomes": [
                {"assignment_id": "old", "outcome": {"type": "set", "value": "First"}},
                {"assignment_id": "missing", "outcome": {"type": "clear"}}]}),
            json!({"type": "outcomes", "outcomes": [{"assignment_id": "old", "outcome": {"type": "set", "value": "x".repeat(8193)}}]}),
        ] {
            assert!(
                store.update("release", 1, change(request.clone())).is_err(),
                "{request}"
            );
            assert_eq!(
                fs::read(dir.path().join("workstreams.json")).unwrap(),
                original
            );
        }
        for (id, revision) in [
            ("release", 0),
            ("release", 2),
            ("missing", 1),
            ("../bad", 1),
        ] {
            assert!(
                store
                    .update(
                        id,
                        revision,
                        change(json!({"type": "notes", "status": "active"}))
                    )
                    .is_err()
            );
            assert_eq!(
                fs::read(dir.path().join("workstreams.json")).unwrap(),
                original
            );
        }
        let mut full = store.get("release").unwrap().workstream;
        full.assignments
            .extend((0..15).map(|i| assignment(&format!("old-{i}"))));
        store.save(full, 1).unwrap();
        let original = fs::read(dir.path().join("workstreams.json")).unwrap();
        assert!(
            store
                .update(
                    "release",
                    2,
                    change(
                        json!({"type": "append_assignments", "assignments": [assignment("new")]})
                    )
                )
                .is_err()
        );
        assert_eq!(
            fs::read(dir.path().join("workstreams.json")).unwrap(),
            original
        );
    }

    #[test]
    fn concurrent_focused_updates_cannot_overwrite_a_winning_revision() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let mut work = sample();
        work.assignments.push(assignment("history"));
        let work = store.save(work, 0).unwrap().workstream;
        let barrier = std::sync::Arc::new(std::sync::Barrier::new(8));
        let handles: Vec<_> = (0..8).map(|index| {
            let store = store.clone();
            let barrier = barrier.clone();
            std::thread::spawn(move || {
                barrier.wait();
                store.update("release", 1, change(serde_json::json!({"type": "notes", "next_action": {"type": "set", "value": format!("Action {index}")}})))
            })
        }).collect();
        let results: Vec<_> = handles
            .into_iter()
            .map(|handle| handle.join().unwrap())
            .collect();
        let winners: Vec<_> = results
            .iter()
            .filter_map(|result| result.as_ref().ok())
            .collect();
        assert_eq!(winners.len(), 1);
        for error in results.iter().filter_map(|result| result.as_ref().err()) {
            assert!(error.to_string().contains("revision conflict"));
        }
        let saved = store.get("release").unwrap();
        assert_eq!(saved.revision, 2);
        assert_eq!(saved.workstream, winners[0].workstream);
        assert_eq!(saved.workstream.assignments, work.assignments);
    }

    #[test]
    fn focused_updates_keep_legacy_hints_and_upgrade_only_on_write() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let original = include_bytes!("../tests/fixtures/heeler-v1-location-hints.json");
        let path = dir.path().join("workstreams.json");
        fs::write(&path, original).unwrap();
        let legacy = store.get("legacy").unwrap();
        let _summary = crate::memory::RecordSummary::from(&legacy);
        assert_eq!(fs::read(&path).unwrap(), original);
        let changed = store
            .update(
                "legacy",
                legacy.revision,
                change(serde_json::json!({"type": "notes", "status": "paused"})),
            )
            .unwrap();
        assert_eq!(changed.workstream.locations, legacy.workstream.locations);
        assert!(changed.workstream.assignments.is_empty());
        assert_eq!(store.get("legacy").unwrap().revision, 2);
        let document: Document = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(document.version, 3);
    }

    #[test]
    fn focused_update_size_limit_does_not_replace_the_file() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let mut document = Document {
            version: 2,
            records: vec![],
            ..Document::default()
        };
        // Fill coarsely, then finely: exercise the byte budget without reaching
        // the independent 256-workstream or 16-active-assignment limits.
        for dense in [true, false] {
            loop {
                let mut work = sample();
                work.id = format!("stream-{}", document.records.len());
                work.purpose = "p".repeat(4096);
                work.next_action = Some("n".repeat(4096));
                work.blocker = Some("b".repeat(4096));
                if dense {
                    work.assignments = (0..12)
                        .map(|index| {
                            let mut assignment = assignment(&format!("old-{index}"));
                            assignment.brief = "x".repeat(8192);
                            assignment
                        })
                        .collect();
                }
                document.records.push(Record {
                    revision: 1,
                    updated_at_unix: 1,
                    workstream: work,
                });
                if serde_json::to_vec_pretty(&document).unwrap().len() as u64 > MAX_BYTES - 1024 {
                    document.records.pop();
                    break;
                }
            }
        }
        assert!(document.records.len() <= 256);
        let original = serde_json::to_vec_pretty(&document).unwrap();
        let path = dir.path().join("workstreams.json");
        fs::write(&path, &original).unwrap();
        let assignments: Vec<_> = (0..4)
            .map(|i| {
                let mut assignment = assignment(&format!("new-{i}"));
                assignment.brief = "x".repeat(8192);
                assignment
            })
            .collect();
        let error = store
            .update(
                "stream-0",
                1,
                change(
                    serde_json::json!({"type": "append_assignments", "assignments": assignments}),
                ),
            )
            .unwrap_err();
        assert!(
            error.to_string().contains("store exceeds size limit"),
            "{error:#}"
        );
        assert_eq!(fs::read(path).unwrap(), original);
    }

    #[test]
    fn round_trip_and_conflict() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        assert!(store.list().unwrap().is_empty());
        let first = store.save(sample(), 0).unwrap();
        assert_eq!(first.revision, 1);
        assert!(store.save(sample(), 0).is_err());
        let mut changed = sample();
        changed.next_action = Some("Write notes".into());
        assert_eq!(store.save(changed, 1).unwrap().revision, 2);
        assert_eq!(
            Store::new(dir.path().to_owned()).list().unwrap()[0].revision,
            2
        );
    }

    #[test]
    fn saves_in_new_nested_state_directories() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().join("nested").join("notes"));
        store.save(sample(), 0).unwrap();
        assert_eq!(store.list().unwrap()[0].revision, 1);
    }

    #[test]
    fn upgrades_version_one_only_when_saving() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let old = serde_json::to_vec(&serde_json::json!({
            "version": 1,
            "records": [{"revision": 1, "updated_at_unix": 1, "workstream": sample()}]
        }))
        .unwrap();
        let path = dir.path().join("workstreams.json");
        fs::write(&path, &old).unwrap();
        let records = store.list().unwrap();
        assert!(records[0].workstream.assignments.is_empty());
        assert_eq!(fs::read(&path).unwrap(), old);
        assert!(!dir.path().join("backups").exists());
        let mut changed = records[0].workstream.clone();
        changed.next_action = Some("Draft notes".into());
        store.save(changed, 1).unwrap();
        let upgraded: serde_json::Value = serde_json::from_slice(&fs::read(path).unwrap()).unwrap();
        assert_eq!(upgraded["version"], 3);
        let backup = fs::read_dir(dir.path().join("backups"))
            .unwrap()
            .next()
            .unwrap()
            .unwrap()
            .path();
        assert_eq!(fs::read(backup).unwrap(), old);
        assert_eq!(upgraded["records"][0]["revision"], 2);
        assert_eq!(
            upgraded["records"][0]["workstream"]["next_action"],
            "Draft notes"
        );
    }

    #[test]
    fn legacy_location_hints_survive_reads_and_current_version_saves() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        let original = include_bytes!("../tests/fixtures/heeler-v1-location-hints.json");
        let path = dir.path().join("workstreams.json");
        fs::write(&path, original).unwrap();
        let records = store.list().unwrap();
        let legacy = &records[0];
        assert_eq!(legacy.workstream.locations.len(), 6);
        assert!(legacy.workstream.assignments.is_empty());
        assert_eq!(fs::read(&path).unwrap(), original);

        // An unrelated update upgrades the envelope, not the remembered hints.
        store.save(sample(), 0).unwrap();
        let upgraded: Document = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        assert_eq!(upgraded.version, 3);
        let preserved = upgraded
            .records
            .iter()
            .find(|r| r.workstream.id == "legacy")
            .unwrap();
        assert_eq!(preserved.revision, legacy.revision);
        assert_eq!(preserved.updated_at_unix, legacy.updated_at_unix);
        assert_eq!(preserved.workstream, legacy.workstream);

        let mut changed = legacy.workstream.clone();
        changed.next_action = Some("Reconcile the retired hints".into());
        store.save(changed.clone(), legacy.revision).unwrap();
        let records = store.list().unwrap();
        let saved = records
            .iter()
            .find(|r| r.workstream.id == "legacy")
            .unwrap();
        assert_eq!(saved.revision, legacy.revision + 1);
        assert_eq!(saved.workstream, changed);
        assert_eq!(saved.workstream.locations, legacy.workstream.locations);
    }

    #[test]
    fn refuses_to_overwrite_corrupt_or_future_data() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        for bytes in [b"not json".as_slice(), br#"{"version":4,"records":[]}"#] {
            fs::write(dir.path().join("workstreams.json"), bytes).unwrap();
            assert!(store.save(sample(), 0).is_err());
            assert!(store.get("release").is_err());
            assert!(
                store
                    .update(
                        "release",
                        1,
                        change(serde_json::json!({"type": "notes", "status": "active"}))
                    )
                    .is_err()
            );
            assert_eq!(
                fs::read(dir.path().join("workstreams.json")).unwrap(),
                bytes
            );
        }
    }

    #[test]
    fn contention_returns_errors_without_changing_data_and_recovers() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        store.save(sample(), 0).unwrap();
        let original = fs::read(dir.path().join("workstreams.json")).unwrap();
        let held_lock = store.lock().unwrap();

        let read_error = store.list().unwrap_err();
        assert!(read_error.to_string().contains("store is busy"));
        let save_error = store.save(sample(), 1).unwrap_err();
        assert!(save_error.to_string().contains("store is busy"));
        assert!(
            store
                .get("release")
                .unwrap_err()
                .to_string()
                .contains("store is busy")
        );
        let error = store
            .update(
                "release",
                1,
                change(serde_json::json!({"type": "notes", "status": "active"})),
            )
            .unwrap_err();
        assert!(error.to_string().contains("store is busy"));
        assert_eq!(
            fs::read(dir.path().join("workstreams.json")).unwrap(),
            original
        );

        drop(held_lock);
        assert_eq!(store.list().unwrap()[0].revision, 1);
        assert_eq!(store.save(sample(), 1).unwrap().revision, 2);
    }

    #[test]
    fn concurrent_updates_cannot_overwrite_the_winning_revision() {
        let dir = tempfile::tempdir().unwrap();
        let store = Store::new(dir.path().to_owned());
        store.save(sample(), 0).unwrap();
        let barrier = std::sync::Arc::new(std::sync::Barrier::new(8));
        let handles: Vec<_> = (0..8)
            .map(|index| {
                let store = store.clone();
                let barrier = barrier.clone();
                std::thread::spawn(move || {
                    let mut work = sample();
                    work.next_action = Some(format!("Action {index}"));
                    barrier.wait();
                    store.save(work, 1)
                })
            })
            .collect();
        let results: Vec<_> = handles
            .into_iter()
            .map(|handle| handle.join().unwrap())
            .collect();
        let winners: Vec<_> = results
            .iter()
            .filter_map(|result| result.as_ref().ok())
            .collect();
        assert_eq!(winners.len(), 1);
        for error in results.iter().filter_map(|result| result.as_ref().err()) {
            assert!(error.to_string().contains("revision conflict"));
        }
        let saved = store.list().unwrap();
        assert_eq!(saved[0].revision, 2);
        assert_eq!(saved[0].workstream, winners[0].workstream);
    }

    #[test]
    fn concurrent_creates_do_not_lose_records() {
        let dir = tempfile::tempdir().unwrap();
        let handles: Vec<_> = (0..8)
            .map(|index| {
                let store = Store::new(dir.path().to_owned());
                std::thread::spawn(move || {
                    let mut work = sample();
                    work.id = format!("work-{index}");
                    store.save(work, 0).unwrap();
                })
            })
            .collect();
        for handle in handles {
            handle.join().unwrap();
        }
        assert_eq!(Store::new(dir.path().to_owned()).list().unwrap().len(), 8);
    }
}
