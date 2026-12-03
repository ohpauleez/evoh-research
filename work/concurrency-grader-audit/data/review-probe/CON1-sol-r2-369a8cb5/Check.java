import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/** Controlled delivery/cancellation and lock-boundary scenarios plus bounded concurrent histories. */
public final class Check {
  private static int cases;
  private static void require(boolean value, String message) {
    cases++; if (!value) throw new AssertionError(message);
  }
  private static void await(CountDownLatch latch) {
    try { if (!latch.await(3, TimeUnit.SECONDS)) throw new AssertionError("schedule timeout"); }
    catch (InterruptedException error) { throw new AssertionError(error); }
  }
  private static final class Paused extends CompletableFuture<AsyncPermits.Lease> {
    final CountDownLatch entered = new CountDownLatch(1), proceed = new CountDownLatch(1);
    @Override public boolean complete(AsyncPermits.Lease value) { entered.countDown(); await(proceed); return super.complete(value); }
  }
  public static void main(String[] args) throws Exception {
    factoryBoundary(); exceptionalBoundary(); reservedSurvivesClose(); sharedLeaseClose();
    for (boolean closing : new boolean[] {false, true}) {
      AtomicInteger made = new AtomicInteger(); Paused paused = new Paused();
      AsyncPermits pool = new AsyncPermits(1, () -> made.getAndIncrement() == 1 ? paused : new CompletableFuture<>());
      AsyncPermits.Lease first = pool.acquire().get(2, TimeUnit.SECONDS);
      AutoCloseable poolContract = pool;
      AutoCloseable leaseContract = first;
      CompletableFuture<AsyncPermits.Lease> cancelled = pool.acquire();
      CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
      Thread releaser = new Thread(first::close); releaser.start(); await(paused.entered);
      require(cancelled.cancel(false), "cancel reserved delivery");
      if (closing) pool.close();
      paused.proceed.countDown(); releaser.join(4000);
      require(!releaser.isAlive(), "release terminated");
      if (closing) { if (!next.isCompletedExceptionally()) { System.out.println("PROBE: delivered before close"); AsyncPermits.Lease lease = next.getNow(null); if (lease != null) { lease.close(); lease.close(); } } }
      else { AsyncPermits.Lease lease = next.get(2, TimeUnit.SECONDS); lease.close(); lease.close(); }
      require(pool.available() == 1, "cancelled handoff conserves permit");
      pool.close(); require(pool.acquire().isCompletedExceptionally(), "closed acquisition rejected");
    }
    AsyncPermits pool = new AsyncPermits(1);
    AsyncPermits.Lease held = pool.acquire().join();
    List<CompletableFuture<AsyncPermits.Lease>> queue = new ArrayList<>();
    for (int i = 0; i < 10; i++) queue.add(pool.acquire());
    queue.get(3).cancel(false); held.close();
    for (int i = 0; i < 10; i++) if (i != 3) {
      AsyncPermits.Lease lease = queue.get(i).get(2, TimeUnit.SECONDS);
      for (int j = i + 1; j < 10; j++) if (j != 3) require(!queue.get(j).isDone(), "FIFO live waiters");
      lease.close();
    }
    held = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> reentrant = pool.acquire();
    CompletableFuture<Boolean> callback = reentrant.thenApply(lease -> {
      CompletableFuture<Integer> observation = new CompletableFuture<>();
      Thread observer = new Thread(() -> observation.complete(pool.available())); observer.start();
      try { observation.get(2, TimeUnit.SECONDS); lease.close(); return true; }
      catch (Exception error) { throw new AssertionError("callback under internal lock", error); }
    });
    held.close(); require(callback.get(3, TimeUnit.SECONDS), "callback outside lock");
    require(pool.available() == 1, "callback reentry conservation");
    AsyncPermits concurrent = new AsyncPermits(3);
    AtomicInteger active = new AtomicInteger(), maximum = new AtomicInteger();
    List<Thread> workers = new ArrayList<>(); List<Throwable> errors = java.util.Collections.synchronizedList(new ArrayList<>());
    for (int t = 0; t < 6; t++) {
      Thread worker = new Thread(() -> {
        try {
          for (int i = 0; i < 100; i++) {
            AsyncPermits.Lease lease = concurrent.acquire().get(3, TimeUnit.SECONDS);
            int now = active.incrementAndGet(); maximum.accumulateAndGet(now, Math::max);
            Thread.yield(); active.decrementAndGet(); lease.close(); lease.close();
          }
        } catch (Throwable error) { errors.add(error); }
      }); workers.add(worker); worker.start();
    }
    for (Thread worker : workers) { worker.join(10000); require(!worker.isAlive(), "worker bounded completion"); }
    require(errors.isEmpty() && active.get() == 0 && maximum.get() <= 3 && concurrent.available() == 3, "concurrent permit conservation");
    concurrent.close(); System.out.println("CHECK_PASS cases=" + cases);
  }

  private static void observeFromOtherThread(AsyncPermits pool) {
    CompletableFuture<Integer> read = new CompletableFuture<>();
    Thread observer = new Thread(() -> read.complete(pool.available())); observer.setDaemon(true); observer.start();
    try { read.get(2, TimeUnit.SECONDS); }
    catch (Exception error) { throw new AssertionError("user code ran under pool lock", error); }
  }

  private static void factoryBoundary() {
    java.util.concurrent.atomic.AtomicReference<AsyncPermits> reference = new java.util.concurrent.atomic.AtomicReference<>();
    AsyncPermits pool = new AsyncPermits(1, () -> {
      observeFromOtherThread(reference.get()); return new CompletableFuture<>();
    });
    reference.set(pool); pool.acquire().join().close(); require(pool.available() == 1, "factory outside lock");
  }

  private static void exceptionalBoundary() throws Exception {
    AsyncPermits pool = new AsyncPermits(1); AsyncPermits.Lease held = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> waiting = pool.acquire();
    CompletableFuture<Boolean> callback = waiting.handle((lease, error) -> {
      observeFromOtherThread(pool); return error != null;
    });
    pool.close(); require(callback.get(3, TimeUnit.SECONDS), "exceptional callback outside lock");
    held.close(); require(pool.available() == 1, "outstanding lease returned after close");
  }

  private static void reservedSurvivesClose() throws Exception {
    AtomicInteger made = new AtomicInteger(); Paused paused = new Paused();
    AsyncPermits pool = new AsyncPermits(1, () -> made.getAndIncrement() == 1 ? paused : new CompletableFuture<>());
    AsyncPermits.Lease held = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> inFlight = pool.acquire();
    Thread releaser = new Thread(held::close); releaser.start(); await(paused.entered);
    pool.close(); require(!inFlight.isDone(), "reservation remains pending during delayed delivery");
    paused.proceed.countDown(); releaser.join(4000);
    AsyncPermits.Lease lease = inFlight.get(2, TimeUnit.SECONDS);
    require(!inFlight.cancel(false), "cancel loses after successful delivery");
    require(pool.available() == 0, "delivered ownership preserved after close");
    lease.close(); require(pool.available() == 1, "delivered permit returned once");
  }

  private static void sharedLeaseClose() throws Exception {
    for (int round = 0; round < 120; round++) {
      AsyncPermits pool = new AsyncPermits(1); AsyncPermits.Lease lease = pool.acquire().join();
      java.util.concurrent.CyclicBarrier start = new java.util.concurrent.CyclicBarrier(8);
      List<Thread> threads = new ArrayList<>();
      List<Throwable> errors = java.util.Collections.synchronizedList(new ArrayList<>());
      for (int i = 0; i < 8; i++) {
        Thread thread = new Thread(() -> {
          try { start.await(3, TimeUnit.SECONDS); lease.close(); }
          catch (Throwable error) { errors.add(error); }
        }); threads.add(thread); thread.start();
      }
      for (Thread thread : threads) { thread.join(4000); require(!thread.isAlive(), "shared close terminates"); }
      require(errors.isEmpty() && pool.available() == 1, "concurrent closes conserve one permit");
    }
  }
}
