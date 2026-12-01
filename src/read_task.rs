use tokio::task::JoinHandle;

/// Abort queued blocking reads when their request disappears. A running read
/// cannot be interrupted; it may finish read-only without scheduling more work.
pub(crate) struct ReadTask<T>(pub JoinHandle<T>);

impl<T> Drop for ReadTask<T> {
    fn drop(&mut self) {
        self.0.abort();
    }
}
