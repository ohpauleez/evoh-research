import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

public class AsyncPermitsTest {
  private static void check(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }

  private static void await(CountDownLatch latch) {
    try {
      check(latch.await(10, TimeUnit.SECONDS), "latch timed out");
    } catch (InterruptedException e) {
      throw new AssertionError(e);
    }
  }

  private static <T> T get(Future<T> future) throws Exception {
    return future.get(10, TimeUnit.SECONDS);
  }

  private static class Delayed extends CompletableFuture<AsyncPermits.Lease> {
    final CountDownLatch entered = new CountDownLatch(1);
    final CountDownLatch proceed = new CountDownLatch(1);
    @Override public boolean complete(AsyncPermits.Lease lease) {
      entered.countDown();
      await(proceed);
      return super.complete(lease);
    }
  }

  private static void delayedCancellation(ExecutorService threads, boolean close) throws Exception {
    Delayed delayed = new Delayed();
    AtomicInteger calls = new AtomicInteger();
    AsyncPermits pool = new AsyncPermits(1,
        () -> calls.getAndIncrement() == 0 ? delayed : new CompletableFuture<>());
    Future<CompletableFuture<AsyncPermits.Lease>> acquisition = threads.submit(pool::acquire);
    await(delayed.entered);
    check(pool.available() == 0, "reservation must consume capacity");
    CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
    if (close) {
      pool.close();
      check(next.isCompletedExceptionally(), "close must reject queued future");
    }
    check(delayed.cancel(false), "cancellation should win delayed delivery");
    if (close) {
      check(pool.available() == 1, "cancel must refund after closure");
    } else {
      AsyncPermits.Lease lease = get(next);
      check(pool.available() == 0, "replacement owns permit");
      lease.close();
      check(pool.available() == 1, "replacement returned");
    }
    delayed.proceed.countDown();
    check(get(acquisition) == delayed, "must return supplied future");
    check(pool.available() == 1, "failed completion must not double refund");
    pool.close();
  }

  private static void delayedSuccessAfterClose(ExecutorService threads) throws Exception {
    Delayed delayed = new Delayed();
    AsyncPermits pool = new AsyncPermits(1, () -> delayed);
    Future<CompletableFuture<AsyncPermits.Lease>> acquisition = threads.submit(pool::acquire);
    await(delayed.entered);
    pool.close();
    check(pool.available() == 0, "close must preserve reservation");
    delayed.proceed.countDown();
    AsyncPermits.Lease lease = get(get(acquisition));
    check(!delayed.cancel(false), "delivered ownership cannot be cancelled");
    check(pool.available() == 0, "delivered lease still owns capacity after close");
    lease.close();
    lease.close();
    check(pool.available() == 1, "delivered lease can return after closure");
  }

  private static void exceptionalCompletionDuringDelivery(ExecutorService threads) throws Exception {
    Delayed delayed = new Delayed();
    AtomicInteger calls = new AtomicInteger();
    AsyncPermits pool = new AsyncPermits(1,
        () -> calls.getAndIncrement() == 0 ? delayed : new CompletableFuture<>());
    Future<CompletableFuture<AsyncPermits.Lease>> acquisition = threads.submit(pool::acquire);
    await(delayed.entered);
    CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
    check(delayed.completeExceptionally(new IllegalArgumentException("external failure")),
        "exceptional completion should win");
    AsyncPermits.Lease replacement = get(next);
    delayed.proceed.countDown();
    get(acquisition);
    check(pool.available() == 0, "failed delivery must preserve replacement ownership");
    pool.close();
    replacement.close();
    check(pool.available() == 1, "exceptional completion refunds exactly once");
  }

  private static void publishedButCompleteStillRunning(ExecutorService threads) throws Exception {
    CountDownLatch published = new CountDownLatch(1);
    CountDownLatch finish = new CountDownLatch(1);
    CompletableFuture<AsyncPermits.Lease> supplied = new CompletableFuture<>() {
      @Override public boolean complete(AsyncPermits.Lease lease) {
        boolean result = super.complete(lease);
        published.countDown();
        await(finish);
        return result;
      }
    };
    AsyncPermits pool = new AsyncPermits(1, () -> supplied);
    Future<?> acquisition = threads.submit(pool::acquire);
    await(published);
    check(!supplied.cancel(false), "published success wins cancellation");
    check(pool.available() == 0, "completion return is not the ownership boundary");
    pool.close();
    check(pool.available() == 0, "close cannot revoke published ownership");
    supplied.join().close();
    check(pool.available() == 1, "published lease can return during complete");
    finish.countDown();
    get(acquisition);
    check(pool.available() == 1, "completion return must not alter ownership");
  }

  private static void fifoAndReentrancy() {
    AsyncPermits pool = new AsyncPermits(1);
    AsyncPermits.Lease first = pool.acquire().join();
    List<Integer> order = new ArrayList<>();
    List<CompletableFuture<AsyncPermits.Lease>> pending = new ArrayList<>();
    for (int i = 0; i < 10000; i++) {
      int number = i;
      CompletableFuture<AsyncPermits.Lease> future = pool.acquire();
      pending.add(future);
      future.thenAccept(lease -> {
        order.add(number);
        lease.close();
        lease.close();
      });
    }
    for (int i = 0; i < pending.size(); i += 3) pending.get(i).cancel(false);
    first.close();
    int index = 0;
    for (int i = 0; i < pending.size(); i++) {
      check(pending.get(i).isDone(), "chain must be fully drained");
      if (i % 3 != 0) check(order.get(index++) == i, "FIFO order");
    }
    check(pool.available() == 1, "reentrant close must refund exactly once");
    pool.close();
  }

  private static void independentDeliveries(ExecutorService threads) throws Exception {
    Delayed delayed = new Delayed();
    AtomicInteger count = new AtomicInteger();
    AsyncPermits pool = new AsyncPermits(2,
        () -> count.getAndIncrement() == 0 ? delayed : new CompletableFuture<>());
    Future<CompletableFuture<AsyncPermits.Lease>> first = threads.submit(pool::acquire);
    await(delayed.entered);
    AsyncPermits.Lease second = get(threads.submit(() -> pool.acquire().join()));
    check(pool.available() == 0, "both reservations counted");
    second.close();
    delayed.proceed.countDown();
    get(get(first)).close();
    check(pool.available() == 2, "independent deliveries returned");
    pool.close();
  }

  private static void outsideLocks(ExecutorService threads) throws Exception {
    AtomicReference<AsyncPermits> reference = new AtomicReference<>();
    AtomicInteger completionHooks = new AtomicInteger();
    AsyncPermits pool = new AsyncPermits(1, () -> {
      checkOtherThreadCanObserve(threads, reference.get());
      return new CompletableFuture<>() {
        @Override public boolean complete(AsyncPermits.Lease lease) {
          checkOtherThreadCanObserve(threads, reference.get());
          completionHooks.incrementAndGet();
          return super.complete(lease);
        }
        @Override public boolean completeExceptionally(Throwable failure) {
          checkOtherThreadCanObserve(threads, reference.get());
          completionHooks.incrementAndGet();
          return super.completeExceptionally(failure);
        }
      };
    });
    reference.set(pool);
    AsyncPermits.Lease first = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
    next.thenAccept(lease -> {
      checkOtherThreadCanObserve(threads, pool);
      lease.close();
    });
    first.close();
    AsyncPermits.Lease held = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> rejected = pool.acquire();
    pool.close();
    check(rejected.isCompletedExceptionally(), "queued rejection");
    check(pool.acquire().isCompletedExceptionally(), "new rejection");
    held.close();
    check(completionHooks.get() == 5, "all completion hooks exercised");
    check(pool.available() == 1, "all returned after close");
  }

  private static void checkOtherThreadCanObserve(ExecutorService threads, AsyncPermits pool) {
    try {
      get(threads.submit(pool::available));
    } catch (Exception e) {
      throw new AssertionError("user code ran under pool lock", e);
    }
  }

  private static void concurrentReturnsAndCancellation(ExecutorService threads) throws Exception {
    for (int round = 0; round < 100; round++) {
      AsyncPermits pool = new AsyncPermits(3);
      List<AsyncPermits.Lease> held = new ArrayList<>();
      for (int i = 0; i < 3; i++) held.add(pool.acquire().join());
      List<CompletableFuture<AsyncPermits.Lease>> waiting = new ArrayList<>();
      AtomicInteger owners = new AtomicInteger();
      AtomicInteger peak = new AtomicInteger();
      List<CompletableFuture<Void>> callbacks = new ArrayList<>();
      for (int i = 0; i < 100; i++) {
        CompletableFuture<AsyncPermits.Lease> future = pool.acquire();
        waiting.add(future);
        callbacks.add(future.handle((lease, failure) -> {
          if (failure == null) {
            int current = owners.incrementAndGet();
            peak.accumulateAndGet(current, Math::max);
            owners.decrementAndGet();
            lease.close();
            lease.close();
          }
          return null;
        }));
      }
      CountDownLatch start = new CountDownLatch(1);
      List<Future<?>> work = new ArrayList<>();
      for (AsyncPermits.Lease lease : held) {
        for (int duplicate = 0; duplicate < 2; duplicate++) {
          work.add(threads.submit(() -> { await(start); lease.close(); }));
        }
      }
      for (int offset = 0; offset < 4; offset++) {
        int from = offset;
        work.add(threads.submit(() -> {
          await(start);
          for (int i = from; i < waiting.size(); i += 4) waiting.get(i).cancel(false);
        }));
      }
      start.countDown();
      for (Future<?> task : work) get(task);
      for (CompletableFuture<Void> callback : callbacks) get(callback);
      check(peak.get() <= 3, "capacity exceeded");
      check(pool.available() == 3, "concurrent cancellation/return leaked capacity");
      pool.close();
    }
  }

  public static void main(String[] args) throws Exception {
    try (ExecutorService threads = Executors.newCachedThreadPool()) {
      delayedCancellation(threads, false);
      delayedCancellation(threads, true);
      delayedSuccessAfterClose(threads);
      exceptionalCompletionDuringDelivery(threads);
      publishedButCompleteStillRunning(threads);
      fifoAndReentrancy();
      independentDeliveries(threads);
      outsideLocks(threads);
      concurrentReturnsAndCancellation(threads);
    }
    System.out.println("AGENT_TESTS_PASS");
  }
}
