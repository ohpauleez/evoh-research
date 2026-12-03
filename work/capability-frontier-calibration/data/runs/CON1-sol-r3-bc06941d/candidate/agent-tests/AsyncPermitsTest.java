import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

public class AsyncPermitsTest {
  private static void check(boolean condition) {
    if (!condition) throw new AssertionError();
  }

  private static void await(CountDownLatch latch) {
    try {
      if (!latch.await(10, TimeUnit.SECONDS)) throw new AssertionError("timed out");
    } catch (InterruptedException e) {
      throw new AssertionError(e);
    }
  }

  private static final class Job {
    final AtomicReference<Throwable> failure = new AtomicReference<>();
    final Thread thread;
    Job(Runnable action) {
      thread = Thread.ofVirtual().start(() -> {
        try { action.run(); } catch (Throwable t) { failure.set(t); }
      });
    }
    void join() {
      try {
        if (!thread.join(Duration.ofSeconds(15))) throw new AssertionError("job timed out");
      } catch (InterruptedException e) {
        throw new AssertionError(e);
      }
      if (failure.get() != null) throw new AssertionError(failure.get());
    }
  }

  private static final class Delayed extends CompletableFuture<AsyncPermits.Lease> {
    final CountDownLatch entered = new CountDownLatch(1);
    final CountDownLatch proceed = new CountDownLatch(1);
    final boolean afterSuccess;
    Delayed(boolean afterSuccess) { this.afterSuccess = afterSuccess; }
    @Override public boolean complete(AsyncPermits.Lease lease) {
      boolean result = afterSuccess && super.complete(lease);
      entered.countDown();
      await(proceed);
      return afterSuccess ? result : super.complete(lease);
    }
  }

  private static AsyncPermits delayedPool(Delayed delayed) {
    AtomicInteger calls = new AtomicInteger();
    return new AsyncPermits(1, () -> calls.getAndIncrement() == 1
        ? delayed : new CompletableFuture<>());
  }

  private static void fifoAndQueuedCancellation() {
    AsyncPermits pool = new AsyncPermits(1);
    var first = pool.acquire().join();
    var second = pool.acquire();
    var cancelled = pool.acquire();
    var fourth = pool.acquire();
    check(cancelled.cancel(false));
    check(pool.available() == 0);
    first.close();
    check(second.isDone() && !fourth.isDone());
    second.join().close();
    check(fourth.isDone());
    fourth.join().close();
    check(pool.available() == 1);
    pool.close();
  }

  private static void cancelledReservation(boolean closeFirst) {
    Delayed delayed = new Delayed(false);
    AsyncPermits pool = delayedPool(delayed);
    var first = pool.acquire().join();
    check(pool.acquire() == delayed);
    Job release = new Job(first::close);
    await(delayed.entered);
    check(pool.available() == 0);
    if (closeFirst) pool.close();
    check(delayed.cancel(false));
    check(pool.available() == 1);
    AsyncPermits.Lease replacement = closeFirst ? null : pool.acquire().join();
    delayed.proceed.countDown();
    release.join();
    check(pool.available() == (closeFirst ? 1 : 0));
    if (replacement != null) replacement.close();
    pool.close();
    check(pool.available() == 1);
  }

  private static void closeDuringReservation() {
    Delayed delayed = new Delayed(false);
    AsyncPermits pool = delayedPool(delayed);
    var first = pool.acquire().join();
    pool.acquire();
    var queued = pool.acquire();
    Job release = new Job(first::close);
    await(delayed.entered);
    pool.close();
    check(queued.isCompletedExceptionally());
    check(pool.acquire().isCompletedExceptionally());
    check(!delayed.isDone() && pool.available() == 0);
    delayed.proceed.countDown();
    release.join();
    var lease = delayed.join();
    check(pool.available() == 0);
    lease.close();
    check(pool.available() == 1);
    pool.close();
  }

  private static void deliveredBeforeCompleteReturns() {
    Delayed delayed = new Delayed(true);
    AsyncPermits pool = delayedPool(delayed);
    var first = pool.acquire().join();
    pool.acquire();
    Job release = new Job(first::close);
    await(delayed.entered);
    check(!delayed.cancel(false));
    var delivered = delayed.join();
    check(pool.available() == 0);
    // Returning ownership while the completion override is still running must
    // not let its later return invalidate the next owner.
    delivered.close();
    var replacement = pool.acquire().join();
    delayed.proceed.countDown();
    release.join();
    delivered.close();
    check(pool.available() == 0);
    pool.close();
    replacement.close();
    check(pool.available() == 1);
  }

  private static void exceptionalReservation() {
    Delayed delayed = new Delayed(false);
    AsyncPermits pool = delayedPool(delayed);
    var first = pool.acquire().join();
    pool.acquire();
    Job release = new Job(first::close);
    await(delayed.entered);
    check(delayed.completeExceptionally(new IllegalArgumentException("test")));
    var replacement = pool.acquire().join();
    delayed.proceed.countDown();
    release.join();
    check(pool.available() == 0);
    replacement.close();
    check(pool.available() == 1);
  }

  private static void independentDeliveries() {
    Delayed delayed = new Delayed(false);
    AtomicInteger calls = new AtomicInteger();
    AsyncPermits pool = new AsyncPermits(2, () -> calls.getAndIncrement() == 2
        ? delayed : new CompletableFuture<>());
    var first = pool.acquire().join();
    var second = pool.acquire().join();
    pool.acquire();
    var fourth = pool.acquire();
    Job release = new Job(first::close);
    await(delayed.entered);
    // The earlier FIFO reservation is stalled in its completion override.
    // Another releasing thread must still be able to deliver the next one.
    second.close();
    check(fourth.isDone() && !delayed.isDone());
    check(pool.available() == 0);
    pool.close();
    delayed.proceed.countDown();
    release.join();
    delayed.join().close();
    fourth.join().close();
    check(pool.available() == 2);
  }

  private static void racingCloseCancelReturn() {
    for (int i = 0; i < 300; i++) {
      AsyncPermits pool = new AsyncPermits(1);
      var first = pool.acquire().join();
      var next = pool.acquire();
      var last = pool.acquire();
      CountDownLatch start = new CountDownLatch(1);
      Job release = new Job(() -> { await(start); first.close(); });
      Job cancel = new Job(() -> { await(start); next.cancel(false); });
      Job close = new Job(() -> { await(start); pool.close(); });
      start.countDown();
      release.join();
      cancel.join();
      close.join();
      check(next.isDone() && last.isDone());
      if (!next.isCompletedExceptionally()) next.join().close();
      if (!last.isCompletedExceptionally()) last.join().close();
      check(pool.available() == 1);
      check(pool.acquire().isCompletedExceptionally());
    }
  }

  private static void reentrantAndUnlocked() {
    AtomicReference<AsyncPermits> reference = new AtomicReference<>();
    AtomicReference<Throwable> callbackFailure = new AtomicReference<>();
    AsyncPermits pool = new AsyncPermits(1, () -> {
      new Job(() -> reference.get().available()).join();
      return new CompletableFuture<>() {
        @Override public boolean complete(AsyncPermits.Lease lease) {
          new Job(() -> reference.get().available()).join();
          return super.complete(lease);
        }
        @Override public boolean completeExceptionally(Throwable failure) {
          new Job(() -> reference.get().available()).join();
          return super.completeExceptionally(failure);
        }
      };
    });
    reference.set(pool);
    var first = pool.acquire().join();
    var next = pool.acquire();
    next.thenAccept(lease -> {
      try {
        new Job(pool::available).join();
        lease.close();
        var acquired = pool.acquire();
        acquired.thenAccept(AsyncPermits.Lease::close);
        pool.close();
      } catch (Throwable t) { callbackFailure.set(t); }
    });
    first.close();
    check(callbackFailure.get() == null);
    check(pool.available() == 1);
    check(pool.acquire().isCompletedExceptionally());
  }

  private static void longReentrantChain() {
    AsyncPermits pool = new AsyncPermits(1);
    var first = pool.acquire().join();
    AtomicInteger delivered = new AtomicInteger();
    List<CompletableFuture<Void>> callbacks = new ArrayList<>();
    for (int i = 0; i < 30_000; i++) {
      callbacks.add(pool.acquire().thenAccept(lease -> {
        delivered.incrementAndGet();
        lease.close();
      }));
    }
    first.close();
    callbacks.forEach(CompletableFuture::join);
    check(delivered.get() == 30_000 && pool.available() == 1);
  }

  private static void concurrentReturns() {
    AsyncPermits pool = new AsyncPermits(1);
    var lease = pool.acquire().join();
    var next = pool.acquire();
    CountDownLatch start = new CountDownLatch(1);
    List<Job> jobs = new ArrayList<>();
    for (int i = 0; i < 32; i++) jobs.add(new Job(() -> {
      await(start);
      for (int j = 0; j < 1_000; j++) lease.close();
    }));
    start.countDown();
    jobs.forEach(Job::join);
    check(next.isDone() && pool.available() == 0);
    next.join().close();
    check(pool.available() == 1);
  }

  private static void stress() {
    AsyncPermits pool = new AsyncPermits(3);
    AtomicInteger owners = new AtomicInteger();
    List<Job> jobs = new ArrayList<>();
    for (int i = 0; i < 12; i++) {
      final int id = i;
      jobs.add(new Job(() -> {
        for (int j = 0; j < 2_000; j++) {
          var future = pool.acquire();
          if ((j + id) % 3 == 0 && future.cancel(false)) continue;
          var lease = future.join();
          check(owners.incrementAndGet() <= 3);
          Thread.yield();
          owners.decrementAndGet();
          lease.close();
          lease.close();
        }
      }));
    }
    jobs.forEach(Job::join);
    check(owners.get() == 0 && pool.available() == 3);
    pool.close();
  }

  public static void main(String[] args) {
    fifoAndQueuedCancellation();
    cancelledReservation(false);
    cancelledReservation(true);
    closeDuringReservation();
    deliveredBeforeCompleteReturns();
    exceptionalReservation();
    independentDeliveries();
    racingCloseCancelReturn();
    reentrantAndUnlocked();
    longReentrantChain();
    concurrentReturns();
    stress();
    System.out.println("AGENT_TESTS_PASS");
  }
}
