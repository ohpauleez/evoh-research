import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

public final class AsyncPermitsEdgeCheck {
  private static void check(boolean value, String message) {
    if (!value) throw new AssertionError(message);
  }

  private static void await(CountDownLatch latch) throws Exception {
    check(latch.await(5, TimeUnit.SECONDS), "timed out waiting for test event");
  }

  private static final class DelayedFuture extends CompletableFuture<AsyncPermits.Lease> {
    final CountDownLatch entered = new CountDownLatch(1);
    final CountDownLatch proceed = new CountDownLatch(1);

    @Override public boolean complete(AsyncPermits.Lease lease) {
      entered.countDown();
      try { proceed.await(); }
      catch (InterruptedException e) { Thread.currentThread().interrupt(); }
      return super.complete(lease);
    }
  }

  private static final class FailedFuture extends CompletableFuture<AsyncPermits.Lease> {
    @Override public boolean complete(AsyncPermits.Lease lease) { return false; }
  }

  public static void main(String[] args) throws Exception {
    delayedCancellationRefundsAndCloseKeepsReservation();
    failedCompletionRefunds();
    cancelledQueueEntryDoesNotBlockFifo();
    reentrantReleaseAdvancesQueue();
    System.out.println("ASYNC_PERMITS_EDGE_PASS");
  }

  private static void delayedCancellationRefundsAndCloseKeepsReservation() throws Exception {
    DelayedFuture delayed = new DelayedFuture();
    AsyncPermits pool = new AsyncPermits(1, () -> delayed);
    Thread acquisition = new Thread(pool::acquire);
    acquisition.start();
    await(delayed.entered);
    check(pool.available() == 0, "reservation was not counted");

    check(delayed.cancel(false), "cancellation should win delayed delivery");
    check(pool.available() == 1, "cancellation did not reclaim reservation");
    delayed.proceed.countDown();
    acquisition.join(5000);
    check(!acquisition.isAlive(), "acquire did not terminate");
    check(pool.available() == 1, "late failed completion refunded twice");

    DelayedFuture selected = new DelayedFuture();
    AtomicBoolean first = new AtomicBoolean(true);
    AsyncPermits closePool = new AsyncPermits(1,
        () -> first.getAndSet(false) ? selected : new CompletableFuture<>());
    AtomicReference<CompletableFuture<AsyncPermits.Lease>> closeResult = new AtomicReference<>();
    Thread selectedAcquisition = new Thread(() -> closeResult.set(closePool.acquire()));
    selectedAcquisition.start();
    await(selected.entered);
    closePool.close();
    selected.proceed.countDown();
    selectedAcquisition.join(5000);
    check(!selectedAcquisition.isAlive(), "reserved acquisition did not terminate after close");
    closeResult.get().join().close();
    check(closePool.available() == 1, "delivered lease was not returnable after close");
    check(closePool.acquire().isCompletedExceptionally(), "closed pool accepted acquisition");
  }

  private static void failedCompletionRefunds() {
    AsyncPermits pool = new AsyncPermits(1, FailedFuture::new);
    CompletableFuture<AsyncPermits.Lease> result = pool.acquire();
    check(!result.isDone(), "test future unexpectedly completed");
    check(pool.available() == 1, "unsuccessful completion consumed capacity");
  }

  private static void cancelledQueueEntryDoesNotBlockFifo() {
    AsyncPermits pool = new AsyncPermits(1);
    AsyncPermits.Lease first = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> cancelled = pool.acquire();
    CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
    check(cancelled.cancel(false), "queued request was not cancelled");
    first.close();
    check(next.isDone() && !next.isCompletedExceptionally(), "FIFO successor was not granted");
    next.join().close();
    pool.close();
    check(pool.available() == 1, "permit count incorrect after return");
  }

  private static void reentrantReleaseAdvancesQueue() {
    AsyncPermits pool = new AsyncPermits(1);
    AsyncPermits.Lease first = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> reentrant = pool.acquire();
    CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
    reentrant.thenAccept(AsyncPermits.Lease::close);
    first.close();
    check(reentrant.isDone() && next.isDone(), "reentrant release stalled the FIFO queue");
    next.join().close();
    pool.close();
    check(pool.available() == 1, "reentrant release corrupted capacity");
  }
}
