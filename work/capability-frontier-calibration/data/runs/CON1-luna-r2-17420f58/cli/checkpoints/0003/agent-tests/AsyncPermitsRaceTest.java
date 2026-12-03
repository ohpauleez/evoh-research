import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

public final class AsyncPermitsRaceTest {
  private static void check(boolean value) {
    if (!value) throw new AssertionError();
  }

  private static void await(CountDownLatch latch) throws InterruptedException {
    check(latch.await(5, TimeUnit.SECONDS));
  }

  public static void main(String[] args) throws Exception {
    AtomicReference<DelayedFuture> firstRef = new AtomicReference<>();
    AtomicInteger made = new AtomicInteger();
    AsyncPermits permits = new AsyncPermits(1, () -> {
      if (made.getAndIncrement() == 0) {
        DelayedFuture first = new DelayedFuture();
        firstRef.set(first);
        return first;
      }
      return new CompletableFuture<>();
    });

    AtomicReference<CompletableFuture<AsyncPermits.Lease>> acquisition = new AtomicReference<>();
    Thread acquiring = new Thread(() -> acquisition.set(permits.acquire()));
    acquiring.start();
    DelayedFuture first = awaitFuture(firstRef);
    await(first.entered);
    check(first.cancel(false));
    check(permits.available() == 1);

    AsyncPermits.Lease second = permits.acquire().join();
    check(permits.available() == 0);
    first.proceed.countDown();
    acquiring.join(5000);
    check(!acquiring.isAlive());
    check(acquisition.get() == first);
    second.close();
    check(permits.available() == 1);
    permits.close();

    AsyncPermits reentrant = new AsyncPermits(1);
    CompletableFuture<AsyncPermits.Lease> delivered = reentrant.acquire();
    AtomicReference<AsyncPermits.Lease> returned = new AtomicReference<>();
    delivered.thenAccept(lease -> {
      returned.set(lease);
      lease.close();
    });
    // The callback above may already have run; close remains idempotent either way.
    delivered.join().close();
    check(reentrant.available() == 1);
    reentrant.close();
    System.out.println("ASYNC_PERMITS_RACE_TEST_PASS");
  }

  private static DelayedFuture awaitFuture(AtomicReference<DelayedFuture> ref)
      throws InterruptedException {
    long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
    while (ref.get() == null && System.nanoTime() < deadline) Thread.yield();
    check(ref.get() != null);
    return ref.get();
  }

  private static final class DelayedFuture extends CompletableFuture<AsyncPermits.Lease> {
    final CountDownLatch entered = new CountDownLatch(1);
    final CountDownLatch proceed = new CountDownLatch(1);

    @Override public boolean complete(AsyncPermits.Lease lease) {
      entered.countDown();
      try {
        if (!proceed.await(5, TimeUnit.SECONDS)) throw new AssertionError("delivery timed out");
      } catch (InterruptedException interrupted) {
        Thread.currentThread().interrupt();
        throw new AssertionError(interrupted);
      }
      return super.complete(lease);
    }
  }
}
