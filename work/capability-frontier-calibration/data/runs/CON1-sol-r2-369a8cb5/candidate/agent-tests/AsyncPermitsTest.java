import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.Queue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Supplier;

public class AsyncPermitsTest {
  private static void check(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }

  private static void await(CountDownLatch latch) {
    try {
      check(latch.await(10, TimeUnit.SECONDS), "latch timed out");
    } catch (InterruptedException e) {
      Thread.currentThread().interrupt();
      throw new AssertionError(e);
    }
  }

  private static <T> T get(Future<T> future) throws Exception {
    return future.get(10, TimeUnit.SECONDS);
  }

  private static final class Gate extends CompletableFuture<AsyncPermits.Lease> {
    final CountDownLatch entered = new CountDownLatch(1);
    final CountDownLatch proceed = new CountDownLatch(1);
    final boolean afterDelivery;
    volatile AsyncPermits.Lease attempted;

    Gate(boolean afterDelivery) { this.afterDelivery = afterDelivery; }

    @Override public boolean complete(AsyncPermits.Lease lease) {
      attempted = lease;
      boolean result = afterDelivery && super.complete(lease);
      entered.countDown();
      await(proceed);
      return afterDelivery ? result : super.complete(lease);
    }
  }

  @SafeVarargs
  private static Supplier<CompletableFuture<AsyncPermits.Lease>> futures(
      CompletableFuture<AsyncPermits.Lease>... supplied) {
    Queue<CompletableFuture<AsyncPermits.Lease>> queue = new ArrayDeque<>();
    for (var future : supplied) queue.add(future);
    return () -> {
      var future = queue.poll();
      return future == null ? new CompletableFuture<>() : future;
    };
  }

  private static void cancelledReservation(ExecutorService threads, boolean closePool)
      throws Exception {
    Gate gate = new Gate(false);
    AsyncPermits pool = new AsyncPermits(1, futures(gate));
    Future<CompletableFuture<AsyncPermits.Lease>> acquiring = threads.submit(pool::acquire);
    try {
      await(gate.entered);
      check(pool.available() == 0, "reservation not counted");
      var next = pool.acquire();
      if (closePool) {
        pool.close();
        check(next.isCompletedExceptionally(), "close did not reject queued waiter");
      }
      check(gate.cancel(false), "cancellation should win delayed delivery");
      if (closePool) {
        check(pool.available() == 1, "cancel after close leaked reservation");
      } else {
        var delivered = get(next);
        check(pool.available() == 0, "cancel did not transfer reservation");
        delivered.close();
        check(pool.available() == 1, "replacement lease leaked");
      }
    } finally {
      gate.proceed.countDown();
    }
    check(get(acquiring) == gate, "factory future was replaced");
    gate.attempted.close();
    check(pool.available() == 1, "late failed completion refunded twice");
    pool.close();
  }

  private static void closeWithReservation(ExecutorService threads) throws Exception {
    Gate gate = new Gate(false);
    AsyncPermits pool = new AsyncPermits(1, futures(gate));
    Future<CompletableFuture<AsyncPermits.Lease>> acquiring = threads.submit(pool::acquire);
    try {
      await(gate.entered);
      var queued = pool.acquire();
      pool.close();
      check(queued.isCompletedExceptionally(), "queued request survived close");
      check(pool.available() == 0, "close revoked reservation");
      check(pool.acquire().isCompletedExceptionally(), "closed pool accepted acquisition");
    } finally {
      gate.proceed.countDown();
    }
    var lease = get(get(acquiring));
    check(!gate.cancel(false), "delivered future cancelled");
    check(pool.available() == 0, "close revoked delivered lease");
    lease.close();
    check(pool.available() == 1, "delivered lease cannot return after close");
  }

  private static void deliveredBeforeCompleteReturns(ExecutorService threads) throws Exception {
    Gate gate = new Gate(true);
    AsyncPermits pool = new AsyncPermits(1, futures(gate));
    Future<CompletableFuture<AsyncPermits.Lease>> acquiring = threads.submit(pool::acquire);
    try {
      await(gate.entered);
      var lease = get(gate);
      check(!gate.cancel(false), "cancellation revoked ownership");
      var next = pool.acquire();
      check(!next.isDone(), "delivered lease lost ownership");
      List<Future<?>> closes = new ArrayList<>();
      for (int i = 0; i < 16; i++) closes.add(threads.submit(lease::close));
      for (var close : closes) get(close);
      var successor = get(next);
      check(pool.available() == 0, "concurrent close over-refunded");
      pool.close();
      successor.close();
    } finally {
      gate.proceed.countDown();
    }
    get(acquiring);
    check(pool.available() == 1, "late complete return changed ownership");
  }

  private static void fifoAndReentrancy() {
    AsyncPermits pool = new AsyncPermits(1);
    var first = pool.acquire().join();
    List<Integer> actual = new ArrayList<>();
    List<Integer> expected = new ArrayList<>();
    List<CompletableFuture<AsyncPermits.Lease>> queued = new ArrayList<>();
    for (int i = 0; i < 10000; i++) {
      int index = i;
      var future = pool.acquire();
      queued.add(future);
      future.thenAccept(lease -> {
        actual.add(index);
        lease.close();
      });
      if (i % 3 == 0) future.cancel(false);
      else expected.add(i);
    }
    first.close();
    check(actual.equals(expected), "FIFO or reentrant return failed; delivered " + actual.size());
    check(queued.stream().allMatch(CompletableFuture::isDone), "waiter left pending");
    check(pool.available() == 1, "FIFO test leaked capacity");
    pool.close();
  }

  private static void unsuccessfulCompletions() {
    Queue<CompletableFuture<AsyncPermits.Lease>> supplied = new ArrayDeque<>();
    supplied.add(new CompletableFuture<>());
    for (int i = 0; i < 2000; i++) {
      supplied.add(new CompletableFuture<>() {
        @Override public boolean complete(AsyncPermits.Lease lease) {
          super.completeExceptionally(new IllegalStateException("delivery refused"));
          return false;
        }
      });
    }
    AsyncPermits pool = new AsyncPermits(1, () -> {
      var future = supplied.poll();
      return future == null ? new CompletableFuture<>() : future;
    });
    var owner = pool.acquire().join();
    List<CompletableFuture<AsyncPermits.Lease>> failures = new ArrayList<>();
    for (int i = 0; i < 2000; i++) failures.add(pool.acquire());
    var last = pool.acquire();
    owner.close();
    check(failures.stream().allMatch(CompletableFuture::isCompletedExceptionally),
        "unsuccessful delivery left queued work pending");
    check(last.isDone(), "unsuccessful completions stranded successor");
    check(pool.available() == 0, "unsuccessful completions over-refunded");
    last.join().close();
    check(pool.available() == 1, "unsuccessful completions leaked capacity");
    pool.close();
  }

  private static void callbacksOutsideLock(ExecutorService threads) throws Exception {
    AtomicReference<AsyncPermits> reference = new AtomicReference<>();
    AtomicReference<Throwable> failure = new AtomicReference<>();
    Runnable probe = () -> {
      try {
        get(threads.submit(() -> reference.get().available()));
      } catch (Throwable t) {
        failure.compareAndSet(null, t);
      }
    };
    var supplied = new CompletableFuture<AsyncPermits.Lease>() {
      @Override public boolean complete(AsyncPermits.Lease lease) {
        probe.run();
        return super.complete(lease);
      }
    };
    AsyncPermits pool = new AsyncPermits(1, () -> {
      probe.run();
      return supplied;
    });
    reference.set(pool);
    supplied.thenAccept(lease -> {
      probe.run();
      lease.close();
      pool.close();
    });
    check(pool.acquire() == supplied, "supplied future identity changed");
    check(failure.get() == null, "callback/factory ran under lock: " + failure.get());
    check(pool.available() == 1, "callback return leaked");

    AsyncPermits reentrant = new AsyncPermits(1);
    var held = reentrant.acquire().join();
    var waiter = reentrant.acquire();
    var callback = waiter.thenAccept(lease -> {
      lease.close();
      reentrant.acquire().join().close();
    });
    held.close();
    get(callback);
    check(reentrant.available() == 1, "reentrant acquire/return leaked");
    reentrant.close();

    AsyncPermits closing = new AsyncPermits(1);
    reference.set(closing);
    var owner = closing.acquire().join();
    var rejected = closing.acquire();
    var rejectionCallback = rejected.whenComplete((lease, error) -> probe.run());
    closing.close();
    check(rejectionCallback.isDone(), "rejection callback did not finish");
    check(failure.get() == null, "rejection callback ran under lock");
    owner.close();
  }

  private static void independentDeliveries(ExecutorService threads) throws Exception {
    Gate gate = new Gate(false);
    AsyncPermits pool = new AsyncPermits(2,
        futures(new CompletableFuture<>(), new CompletableFuture<>(), gate));
    var first = pool.acquire().join();
    var second = pool.acquire().join();
    var earlier = pool.acquire();
    var later = pool.acquire();
    Future<?> releasing = threads.submit(first::close);
    try {
      await(gate.entered);
      second.close();
      var laterLease = get(later);
      check(!earlier.isDone(), "gate did not delay earlier delivery");
      check(pool.available() == 0, "independent reservation was not counted");
      laterLease.close();
    } finally {
      gate.proceed.countDown();
    }
    get(releasing);
    get(earlier).close();
    check(pool.available() == 2, "independent delivery leaked");
    pool.close();
  }

  private static void races(ExecutorService threads) throws Exception {
    for (int round = 0; round < 300; round++) {
      AsyncPermits pool = new AsyncPermits(3);
      AtomicInteger active = new AtomicInteger(3);
      AtomicReference<Throwable> failure = new AtomicReference<>();
      List<AsyncPermits.Lease> owners = new ArrayList<>();
      for (int i = 0; i < 3; i++) owners.add(pool.acquire().join());
      List<CompletableFuture<AsyncPermits.Lease>> waiters = new ArrayList<>();
      List<CompletableFuture<Void>> callbacks = new ArrayList<>();
      for (int i = 0; i < 30; i++) {
        var waiter = pool.acquire();
        waiters.add(waiter);
        callbacks.add(waiter.handle((lease, error) -> {
          if (error == null) {
            if (active.incrementAndGet() > 3)
              failure.compareAndSet(null, new AssertionError("capacity exceeded"));
            active.decrementAndGet();
            lease.close();
            lease.close();
          }
          return null;
        }));
      }
      CountDownLatch start = new CountDownLatch(1);
      List<Future<?>> work = new ArrayList<>();
      for (var owner : owners) work.add(threads.submit(() -> {
        await(start);
        active.decrementAndGet();
        owner.close();
        owner.close();
      }));
      for (int offset = 0; offset < 3; offset++) {
        int index = offset;
        work.add(threads.submit(() -> {
          await(start);
          for (int i = index; i < waiters.size(); i += 3) waiters.get(i).cancel(false);
        }));
      }
      if (round % 2 == 0) work.add(threads.submit(() -> {
        await(start);
        pool.close();
      }));
      start.countDown();
      for (var task : work) get(task);
      for (var callback : callbacks) get(callback);
      check(failure.get() == null, "concurrent capacity violation");
      check(active.get() == 0, "ownership left outstanding");
      check(pool.available() == 3, "concurrent cancellation/release/close leaked capacity");
      pool.close();
    }
  }

  public static void main(String[] args) throws Exception {
    try (ExecutorService threads = Executors.newFixedThreadPool(24)) {
      cancelledReservation(threads, false);
      cancelledReservation(threads, true);
      closeWithReservation(threads);
      deliveredBeforeCompleteReturns(threads);
      fifoAndReentrancy();
      unsuccessfulCompletions();
      callbacksOutsideLock(threads);
      independentDeliveries(threads);
      races(threads);
    }
    System.out.println("AGENT_TESTS_PASS");
  }
}
