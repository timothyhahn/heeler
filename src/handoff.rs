mod attention;
pub(crate) use attention::wait;

use crate::assignment::{Assignment, Delivery};
use crate::model::validate_id;
use anyhow::{Context, Result, ensure};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;

/// Durable facts exchanged by worker and lead, independent of terminal readiness.
#[derive(Debug, Default, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Interaction {
    #[serde(default)]
    pub revision: u64,
    #[serde(default)]
    pub questions: Vec<Question>,
    pub report: Option<Report>,
    pub resolution: Option<Resolution>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Question {
    pub id: String,
    pub text: String,
    pub answer: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
pub struct Report {
    pub summary: String,
    pub text: String,
    #[serde(default)]
    pub artifacts: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize, JsonSchema)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum Resolution {
    Finished { note: String },
    Cancelled { reason: String },
}

/// Every publication is explicit; a worker report is never automatic acceptance.
#[derive(Debug, Deserialize, JsonSchema)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum AssignmentChange {
    Question { id: String, text: String },
    Answer { question_id: String, text: String },
    Report { report: Report },
    Finish { note: String },
    Cancel { reason: String },
}

fn bounded_text(text: &str, limit: usize, field: &str) -> Result<()> {
    ensure!(
        !text.trim().is_empty() && text.len() <= limit && !text.contains('\0'),
        "{field} must be nonblank, at most {limit} UTF-8 bytes, without NUL"
    );
    Ok(())
}

impl Interaction {
    pub fn is_empty(&self) -> bool {
        self == &Self::default()
    }

    pub fn pending_questions(&self) -> usize {
        self.questions
            .iter()
            .filter(|question| question.answer.is_none())
            .count()
    }

    pub fn validate(&self) -> Result<()> {
        ensure!(
            self.questions.len() <= 32,
            "at most 32 questions per bounded assignment"
        );
        let mut ids = HashSet::new();
        for question in &self.questions {
            validate_id(&question.id)?;
            ensure!(ids.insert(&question.id), "duplicate question ID");
            bounded_text(&question.text, 8192, "question")?;
            if let Some(answer) = &question.answer {
                bounded_text(answer, 8192, "answer")?;
            }
        }
        if let Some(report) = &self.report {
            bounded_text(&report.summary, 2048, "report summary")?;
            bounded_text(&report.text, 65_536, "report text")?;
            ensure!(
                report.artifacts.len() <= 16,
                "at most 16 report artifact references"
            );
            for artifact in &report.artifacts {
                bounded_text(artifact, 4096, "artifact reference")?;
            }
        }
        match &self.resolution {
            Some(Resolution::Finished { note }) => {
                bounded_text(note, 8192, "acceptance note")?;
                ensure!(
                    self.pending_questions() == 0,
                    "answer outstanding questions before finishing"
                );
            }
            Some(Resolution::Cancelled { reason }) => {
                bounded_text(reason, 8192, "cancellation reason")?
            }
            None => {}
        }
        Ok(())
    }
}

impl AssignmentChange {
    pub(crate) fn apply(self, assignment: &mut Assignment) -> Result<()> {
        ensure!(
            assignment.interaction.resolution.is_none(),
            "assignment is already finished or cancelled"
        );
        let interaction = &mut assignment.interaction;
        match self {
            Self::Question { id, text } => {
                ensure!(
                    assignment.delivery != Delivery::Prepared,
                    "assignment has not been sent"
                );
                validate_id(&id)?;
                ensure!(
                    !interaction
                        .questions
                        .iter()
                        .any(|question| question.id == id),
                    "question ID already exists; read its answer instead of republishing"
                );
                bounded_text(&text, 8192, "question")?;
                interaction.questions.push(Question {
                    id,
                    text,
                    answer: None,
                });
            }
            Self::Answer { question_id, text } => {
                bounded_text(&text, 8192, "answer")?;
                let question = interaction
                    .questions
                    .iter_mut()
                    .find(|question| question.id == question_id)
                    .context("question not found")?;
                ensure!(
                    question.answer.is_none(),
                    "question already answered; answers are preserved"
                );
                question.answer = Some(text);
            }
            Self::Report { report } => {
                ensure!(
                    assignment.delivery != Delivery::Prepared,
                    "assignment has not been sent"
                );
                ensure!(
                    interaction.report.is_none(),
                    "report already published; use a new assignment for another attempt"
                );
                // Keep the legacy outcome reader useful without treating the claim as acceptance.
                assignment.outcome = Some(report.summary.clone());
                interaction.report = Some(report);
            }
            Self::Finish { note } => {
                ensure!(
                    interaction.report.is_some() || assignment.outcome.is_some(),
                    "inspect a published report or recorded outcome before finishing"
                );
                interaction.resolution = Some(Resolution::Finished { note });
            }
            Self::Cancel { reason } => {
                interaction.resolution = Some(Resolution::Cancelled { reason });
            }
        }
        interaction.revision = interaction
            .revision
            .checked_add(1)
            .context("interaction revision overflow")?;
        assignment.validate()
    }
}

#[derive(Debug, Clone, Copy, Deserialize, Serialize, JsonSchema)]
#[serde(rename_all = "snake_case")]
pub enum Audience {
    Lead,
    Worker,
}

#[derive(Debug, Serialize)]
pub struct AttentionItem {
    pub workstream_id: String,
    pub assignment_id: String,
    pub kind: &'static str,
    pub question_id: Option<String>,
    pub interaction_revision: u64,
    pub pending_questions: usize,
}

impl AttentionItem {
    pub(crate) fn from_assignment(
        workstream_id: &str,
        assignment: &Assignment,
        audience: Audience,
    ) -> Vec<Self> {
        let interaction = &assignment.interaction;
        let item = |kind, question_id| Self {
            workstream_id: workstream_id.into(),
            assignment_id: assignment.id.clone(),
            kind,
            question_id,
            interaction_revision: interaction.revision,
            pending_questions: interaction.pending_questions(),
        };
        match audience {
            Audience::Lead => {
                let kind = if interaction.resolution.is_some() {
                    return Vec::new();
                } else if interaction.pending_questions() > 0 {
                    "question"
                } else if interaction.report.is_some() {
                    "report"
                } else {
                    return Vec::new();
                };
                vec![item(kind, None)]
            }
            Audience::Worker => {
                if let Some(resolution) = &interaction.resolution {
                    let kind = match resolution {
                        Resolution::Cancelled { .. } => "cancelled",
                        Resolution::Finished { .. } => "finished",
                    };
                    return vec![item(kind, None)];
                }
                interaction
                    .questions
                    .iter()
                    .filter(|question| question.answer.is_some())
                    .map(|question| item("answer", Some(question.id.clone())))
                    .collect()
            }
        }
    }
}

#[derive(Debug, Serialize)]
pub struct Attention {
    /// Actual store used by this server, for an explicitly enabled harness watcher.
    pub store_dir: String,
    pub revision: u64,
    pub items: Vec<AttentionItem>,
    pub untrusted: bool,
}
