use super::Attention;
use crate::read_task::ReadTask;
use anyhow::{Context, Result, ensure};
use serde::Serialize;
use std::sync::Arc;
use std::time::Duration;
use tokio::time::Instant;

#[derive(Debug, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum AttentionResult {
    Current,
    Changed,
    Timeout,
}

#[derive(Debug, Serialize)]
pub struct AttentionRead {
    pub result: AttentionResult,
    pub snapshot: Option<Attention>,
    pub elapsed_ms: u64,
}

/// Wait for coordination facts, not note edits, terminal state or task success.
pub(crate) async fn wait<F>(after_revision: u64, wait_ms: u64, reader: F) -> Result<AttentionRead>
where
    F: Fn() -> Result<Attention> + Send + Sync + 'static,
{
    ensure!(
        wait_ms <= 60_000,
        "attention wait must be 0–60000 milliseconds"
    );
    let started = Instant::now();
    let deadline = (wait_ms > 0).then(|| started + Duration::from_millis(wait_ms));
    let reader = Arc::new(reader);
    let mut last = None;
    let finish = |result, snapshot| AttentionRead {
        result,
        snapshot,
        elapsed_ms: started.elapsed().as_millis().min(u64::MAX as u128) as u64,
    };
    loop {
        if deadline.is_some_and(|limit| Instant::now() >= limit) {
            return Ok(finish(AttentionResult::Timeout, last));
        }
        let read = Arc::clone(&reader);
        let mut task = ReadTask(tokio::task::spawn_blocking(move || {
            let snapshot = read();
            (Instant::now(), snapshot)
        }));
        let (at, snapshot) = if let Some(limit) = deadline {
            tokio::select! {
                biased;
                result = &mut task.0 => result.context("attention reader failed")?,
                _ = tokio::time::sleep_until(limit) => return Ok(finish(AttentionResult::Timeout, last)),
            }
        } else {
            (&mut task.0).await.context("attention reader failed")?
        };
        let snapshot = snapshot?;
        ensure!(
            snapshot.revision >= after_revision,
            "attention cursor regressed; reconcile the selected store before waiting again"
        );
        if deadline.is_some_and(|limit| at > limit) {
            return Ok(finish(AttentionResult::Timeout, last));
        }
        let changed = snapshot.revision > after_revision;
        last = Some(snapshot);
        if changed {
            return Ok(finish(AttentionResult::Changed, last));
        }
        let Some(limit) = deadline else {
            return Ok(finish(AttentionResult::Current, last));
        };
        tokio::time::sleep_until((at + Duration::from_millis(500)).min(limit)).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    fn snapshot(revision: u64) -> Attention {
        Attention {
            store_dir: "/synthetic/coordination".into(),
            revision,
            items: Vec::new(),
            untrusted: true,
        }
    }

    #[tokio::test]
    async fn immediate_reads_and_changes_use_coordination_cursors() {
        let current = wait(3, 0, || Ok(snapshot(3))).await.unwrap();
        assert_eq!(current.result, AttentionResult::Current);
        let changed = wait(3, 0, || Ok(snapshot(4))).await.unwrap();
        assert_eq!(changed.result, AttentionResult::Changed);
        assert!(wait(3, 0, || Ok(snapshot(2))).await.is_err());
    }

    #[tokio::test]
    async fn timeout_retains_the_last_read_without_scheduling_more() {
        let count = Arc::new(AtomicUsize::new(0));
        let reads = Arc::clone(&count);
        let result = wait(0, 20, move || {
            reads.fetch_add(1, Ordering::SeqCst);
            Ok(snapshot(0))
        })
        .await
        .unwrap();
        assert_eq!(result.result, AttentionResult::Timeout);
        // A saturated blocking executor may not complete the initial read in
        // this budget. Neither that case nor a completed read schedules another.
        if let Some(snapshot) = result.snapshot {
            assert_eq!(snapshot.revision, 0);
        }
        assert!(count.load(Ordering::SeqCst) <= 1);
    }

    #[tokio::test]
    async fn reader_errors_are_not_silently_reported_as_pending() {
        let error = wait(0, 1000, || anyhow::bail!("corrupt profile"))
            .await
            .unwrap_err();
        assert!(error.to_string().contains("corrupt profile"));
    }
}
