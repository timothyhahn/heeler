use super::{ArchiveRef, Document, Store, create_state_dir, sync_directory};
use crate::assignment::Assignment;
use crate::handoff::{AssignmentChange, Attention, AttentionItem, Audience};
use crate::model::{Record, Workstream, validate_id};
use anyhow::{Context, Result, ensure};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs::{self, File};
use std::io::{Read, Write};

// Every handoff admitted to the active document must also fit its archive,
// including JSON escaping. Archival must never become a terminal dead end.
const MAX_ARCHIVE_BYTES: u64 = super::MAX_BYTES;

#[cfg(test)]
mod tests;

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Archived {
    version: u32,
    workstream_id: String,
    assignment: Assignment,
}

#[derive(Debug, Serialize)]
pub struct AssignmentView {
    pub workstream_id: String,
    pub record_revision: u64,
    pub assignment: Assignment,
    pub archived: bool,
}

#[derive(Debug, Serialize)]
pub struct AssignmentListing {
    pub assignment_id: String,
    pub archived: bool,
}

impl Document {
    pub(super) fn validate_archives(&self) -> Result<()> {
        let mut ids = HashSet::new();
        let mut files = HashSet::new();
        for entry in &self.archives {
            validate_id(&entry.workstream_id)?;
            validate_id(&entry.assignment_id)?;
            ensure!(
                !entry.file_name.is_empty()
                    && entry.file_name.len() <= 128
                    && entry
                        .file_name
                        .bytes()
                        .all(|byte| byte.is_ascii_alphanumeric()
                            || matches!(byte, b'.' | b'-' | b'_'))
                    && entry.file_name.starts_with("assignment-")
                    && entry.file_name.ends_with(".json"),
                "invalid archive file name"
            );
            ensure!(
                ids.insert((&entry.workstream_id, &entry.assignment_id))
                    && files.insert(&entry.file_name),
                "duplicate archive reference"
            );
            let record = self
                .records
                .iter()
                .find(|record| record.workstream.id == entry.workstream_id)
                .context("archive references a missing workstream")?;
            ensure!(
                !record
                    .workstream
                    .assignments
                    .iter()
                    .any(|assignment| assignment.id == entry.assignment_id),
                "assignment appears in both active and archived history"
            );
        }
        Ok(())
    }

    pub(super) fn check_active_ids(&self, workstream: &Workstream) -> Result<()> {
        for assignment in &workstream.assignments {
            ensure!(
                !self
                    .archives
                    .iter()
                    .any(|entry| entry.workstream_id == workstream.id
                        && entry.assignment_id == assignment.id),
                "assignment ID was archived; use a new ID for another attempt"
            );
        }
        Ok(())
    }
}

impl Store {
    /// The public whole-record boundary preserves all existing handoffs. Internal
    /// dispatch still needs revision-checked delivery transitions through save().
    pub fn save_external(&self, workstream: Workstream, expected_revision: u64) -> Result<Record> {
        workstream.validate()?;
        let _lock = self.lock()?;
        let document = self.read_locked()?;
        let previous = document
            .records
            .iter()
            .find(|record| record.workstream.id == workstream.id);
        ensure!(
            previous.map_or(0, |record| record.revision) == expected_revision,
            "revision conflict; reread and reconcile"
        );
        if let Some(previous) = previous {
            for old in &previous.workstream.assignments {
                ensure!(
                    workstream
                        .assignments
                        .iter()
                        .any(|assignment| assignment == old),
                    "whole-record replacement cannot remove or rewrite assignment {}; use focused updates or explicit archival",
                    old.id
                );
            }
        }
        for assignment in &workstream.assignments {
            let existing = previous.is_some_and(|record| {
                record
                    .workstream
                    .assignments
                    .iter()
                    .any(|old| old.id == assignment.id)
            });
            if !existing {
                ensure!(
                    assignment.delivery == crate::assignment::Delivery::Prepared
                        && assignment.outcome.is_none()
                        && assignment.interaction.is_empty(),
                    "new assignments must be prepared without outcomes or interaction history"
                );
            }
        }
        self.save_locked(document, workstream, expected_revision)
    }

    pub fn update_assignment(
        &self,
        workstream_id: &str,
        assignment_id: &str,
        expected_revision: u64,
        expected_binding: Option<&str>,
        change: AssignmentChange,
    ) -> Result<AssignmentView> {
        validate_id(workstream_id)?;
        validate_id(assignment_id)?;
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
        let assignment = workstream
            .assignments
            .iter_mut()
            .find(|assignment| assignment.id == assignment_id)
            .context("active assignment not found; archived handoffs are read-only")?;
        ensure!(
            assignment.binding.as_deref() == expected_binding,
            "handoff binding mismatch; inspect the assigned handoff and Heeler profile instead of publishing elsewhere"
        );
        change.apply(assignment)?;
        let updated = assignment.clone();
        let record = self.save_locked(document, workstream, expected_revision)?;
        Ok(AssignmentView {
            workstream_id: workstream_id.into(),
            record_revision: record.revision,
            assignment: updated,
            archived: false,
        })
    }

    pub fn assignment(&self, workstream_id: &str, assignment_id: &str) -> Result<AssignmentView> {
        validate_id(workstream_id)?;
        validate_id(assignment_id)?;
        let _lock = self.lock()?;
        let document = self.read_locked()?;
        self.assignment_in(&document, workstream_id, assignment_id)
    }

    fn assignment_in(
        &self,
        document: &Document,
        workstream_id: &str,
        assignment_id: &str,
    ) -> Result<AssignmentView> {
        let record = document
            .records
            .iter()
            .find(|record| record.workstream.id == workstream_id)
            .context("workstream not found")?;
        if let Some(assignment) = record
            .workstream
            .assignments
            .iter()
            .find(|assignment| assignment.id == assignment_id)
        {
            return Ok(AssignmentView {
                workstream_id: workstream_id.into(),
                record_revision: record.revision,
                assignment: assignment.clone(),
                archived: false,
            });
        }
        let entry = document
            .archives
            .iter()
            .find(|entry| {
                entry.workstream_id == workstream_id && entry.assignment_id == assignment_id
            })
            .context("assignment not found")?;
        let directory = self.root.join("archive");
        ensure!(
            !directory.is_symlink(),
            "managed archive directory must not be a symlink"
        );
        let path = directory.join(&entry.file_name);
        ensure!(
            fs::symlink_metadata(&path)?.file_type().is_file(),
            "archive is not a regular file"
        );
        let mut bytes = Vec::new();
        File::open(path)?
            .take(MAX_ARCHIVE_BYTES + 1)
            .read_to_end(&mut bytes)?;
        ensure!(
            bytes.len() as u64 <= MAX_ARCHIVE_BYTES,
            "archive exceeds size limit"
        );
        let archived: Archived = serde_json::from_slice(&bytes)
            .context("invalid assignment archive; original left untouched")?;
        ensure!(
            archived.version == 1
                && archived.workstream_id == workstream_id
                && archived.assignment.id == assignment_id,
            "archive identity/version mismatch"
        );
        archived.assignment.validate()?;
        Ok(AssignmentView {
            workstream_id: workstream_id.into(),
            record_revision: record.revision,
            assignment: archived.assignment,
            archived: true,
        })
    }

    pub fn assignment_list(
        &self,
        workstream_id: &str,
        offset: usize,
        limit: usize,
    ) -> Result<Vec<AssignmentListing>> {
        validate_id(workstream_id)?;
        ensure!((1..=100).contains(&limit), "list limit must be 1–100");
        let _lock = self.lock()?;
        let document = self.read_locked()?;
        let record = document
            .records
            .iter()
            .find(|record| record.workstream.id == workstream_id)
            .context("workstream not found")?;
        let mut rows: Vec<_> = record
            .workstream
            .assignments
            .iter()
            .map(|assignment| AssignmentListing {
                assignment_id: assignment.id.clone(),
                archived: false,
            })
            .chain(
                document
                    .archives
                    .iter()
                    .filter(|entry| entry.workstream_id == workstream_id)
                    .map(|entry| AssignmentListing {
                        assignment_id: entry.assignment_id.clone(),
                        archived: true,
                    }),
            )
            .collect();
        rows.sort_by(|left, right| left.assignment_id.cmp(&right.assignment_id));
        Ok(rows.into_iter().skip(offset).take(limit).collect())
    }

    pub fn archive_assignment(
        &self,
        workstream_id: &str,
        assignment_id: &str,
        expected_revision: u64,
        expected_binding: Option<&str>,
    ) -> Result<Record> {
        validate_id(workstream_id)?;
        validate_id(assignment_id)?;
        let _lock = self.lock()?;
        let mut document = self.read_locked()?;
        let record = document
            .records
            .iter()
            .find(|record| record.workstream.id == workstream_id)
            .context("workstream not found")?;
        ensure!(
            record.revision == expected_revision,
            "revision conflict; reread and reconcile"
        );
        let mut workstream = record.workstream.clone();
        let index = workstream
            .assignments
            .iter()
            .position(|assignment| assignment.id == assignment_id)
            .context("active assignment not found")?;
        let assignment = workstream.assignments.remove(index);
        ensure!(
            assignment.binding.as_deref() == expected_binding,
            "handoff binding mismatch; reread before archiving"
        );
        ensure!(
            assignment.interaction.resolution.is_some(),
            "finish or cancel the assignment explicitly before archiving"
        );
        let directory = self.root.join("archive");
        ensure!(
            !directory.is_symlink(),
            "managed archive directory must not be a symlink"
        );
        create_state_dir(&directory)?;
        let mut file = tempfile::Builder::new()
            .prefix("assignment-")
            .suffix(".json")
            .tempfile_in(&directory)?;
        let archived = Archived {
            version: 1,
            workstream_id: workstream_id.into(),
            assignment,
        };
        let bytes = serde_json::to_vec_pretty(&archived)?;
        ensure!(
            bytes.len() as u64 <= MAX_ARCHIVE_BYTES,
            "archive exceeds size limit"
        );
        file.write_all(&bytes)?;
        file.as_file().sync_all()?;
        let (_file, path) = file.keep()?;
        sync_directory(&directory)?;
        let file_name = path
            .file_name()
            .context("archive name missing")?
            .to_str()
            .context("archive name is not UTF-8")?
            .to_owned();
        document.archives.push(ArchiveRef {
            workstream_id: workstream_id.into(),
            assignment_id: assignment_id.into(),
            file_name,
        });
        // The archive is durable before the active record releases its slot. A
        // failed index commit may retain an unreferenced archive, never lose work.
        self.save_locked(document, workstream, expected_revision)
            .context("archive file retained; reread the workstream before retrying archival")
    }

    pub fn attention(
        &self,
        audience: Audience,
        workstream_id: Option<&str>,
        assignment_id: Option<&str>,
    ) -> Result<Attention> {
        let workstream_ids: Vec<_> = workstream_id.into_iter().collect();
        self.read_attention(audience, &workstream_ids, assignment_id, false)
    }

    /// Harness notification readers must not initialize a mistyped profile path.
    pub fn attention_existing(
        &self,
        audience: Audience,
        workstream_ids: &[&str],
        assignment_id: Option<&str>,
    ) -> Result<Attention> {
        self.read_attention(audience, workstream_ids, assignment_id, true)
    }

    fn read_attention(
        &self,
        audience: Audience,
        workstream_ids: &[&str],
        assignment_id: Option<&str>,
        existing_only: bool,
    ) -> Result<Attention> {
        for id in workstream_ids {
            validate_id(id)?;
        }
        let selected: HashSet<_> = workstream_ids.iter().copied().collect();
        if let Some(id) = assignment_id {
            validate_id(id)?;
        }
        ensure!(
            assignment_id.is_none() || selected.len() == 1,
            "an assignment filter requires exactly one workstream"
        );
        ensure!(
            !matches!(audience, Audience::Worker) || assignment_id.is_some(),
            "worker attention requires one explicit assignment"
        );
        let _lock = if existing_only {
            self.lock_existing()?
        } else {
            self.lock()?
        };
        let document = self.read_locked()?;
        let mut revision = document.revision;
        let mut items = Vec::new();
        if matches!(audience, Audience::Worker) {
            let workstream_id = workstream_ids[0];
            let assignment_id = assignment_id.context("worker attention requires an assignment")?;
            let view = self.assignment_in(&document, workstream_id, assignment_id)?;
            revision = view.assignment.interaction.revision;
            items.extend(AttentionItem::from_assignment(
                workstream_id,
                &view.assignment,
                audience,
            ));
        } else {
            for record in &document.records {
                if !selected.is_empty() && !selected.contains(record.workstream.id.as_str()) {
                    continue;
                }
                for assignment in &record.workstream.assignments {
                    if assignment_id.is_some_and(|id| id != assignment.id) {
                        continue;
                    }
                    items.extend(AttentionItem::from_assignment(
                        &record.workstream.id,
                        assignment,
                        audience,
                    ));
                }
            }
        }
        Ok(Attention {
            store_dir: fs::canonicalize(&self.root)?.to_string_lossy().into(),
            revision,
            items,
            untrusted: true,
        })
    }
}
