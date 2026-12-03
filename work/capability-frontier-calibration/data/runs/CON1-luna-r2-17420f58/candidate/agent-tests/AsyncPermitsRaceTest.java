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
    CountDownLatch firstCreated = new CountDownLatch(1);
    AtomicInteger made = new AtomicInteger();
    AsyncPermits permits = new AsyncPermits(1, () -> {
      if (made.getAndIncrement() == 0) {
        DelayedFuture first = new DelayedFuture();
        firstRef.set(first);
        firstCreated.countDown();
        return first;
      }
      return new CompletableFuture<>();
    });

    AtomicReference<CompletableFuture<AsyncPermits.Lease>> acquisition = new AtomicReference<>();
    Thread acquiring = new Thread(() -> acquisition.set(permits.acquire()));
    acquiring.start();
    await(firstCreated);
    DelayedFuture first = firstRef.get();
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
    delivered.thenAccept(AsyncPermits.Lease::close);
    delivered.join().close();
    check(reentrant.available() == 1);
    reentrant.close();

    AtomicReference<DelayedFuture> selectedRef = new AtomicReference<>();
    CountDownLatch selectedCreated = new CountDownLatch(1);
    AsyncPermits closing = new AsyncPermits(1, () -> {
      DelayedFuture future = new DelayedFuture();
      selectedRef.set(future);
      selectedCreated.countDown();
      return future;
    });
    AtomicReference<CompletableFuture<AsyncPermits.Lease>> selectedAcquisition =
        new AtomicReference<>();
    Thread selectedThread = new Thread(() -> selectedAcquisition.set(closing.acquire()));
    selectedThread.start();
    await(selectedCreated);
    DelayedFuture selected = selectedRef.get();
    await(selected.entered);
    closing.close();
    selected.proceed.countDown();
    selectedThread.join(5000);
    check(!selectedThread.isAlive());
    AsyncPermits.Lease afterClose = selectedAcquisition.get().join();
    afterClose.close();
    check(closing.available() == 1);

    AsyncPermits queuedClose = new AsyncPermits(1);
    AsyncPermits.Lease held = queuedClose.acquire().join();
    CompletableFuture<AsyncPermits.Lease> rejected = queuedClose.acquire();
    queuedClose.close();
    check(rejected.isCompletedExceptionally());
    check(queuedClose.available() == 0);
    held.close();
    check(queuedClose.available() == 1);
    System.out.println("ASYNC_PERMITS_RACE_TEST_PASS");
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
