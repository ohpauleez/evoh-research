import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;

/** Contract-based controlled schedules. An optional scenario argument isolates a fault control. */
public final class Check {
  private static int cases;
  private Check() {}

  /** Record an assertion ID linked to the public contract; false is a semantic test failure. */
  private static void require(boolean value, String id) {
    cases++;
    if (!value) throw new AssertionError(id);
  }

  /** Wait for a controlled actor; timeout is an invalid schedule, not an intended fault kill. */
  private static void await(CountDownLatch latch) {
    try { require(latch.await(3, TimeUnit.SECONDS), "SCHEDULE"); }
    catch (InterruptedException error) { throw new AssertionError("SCHEDULE", error); }
  }

  /** A delivery seam delays completion without changing CompletableFuture's result semantics. */
  private static final class Paused extends CompletableFuture<AsyncPermits.Lease> {
    final CountDownLatch entered = new CountDownLatch(1);
    final CountDownLatch proceed = new CountDownLatch(1);
    @Override public boolean complete(AsyncPermits.Lease lease) {
      entered.countDown(); await(proceed); return super.complete(lease);
    }
  }

  /** Run all scenarios or one named control; CHECK_PASS is emitted only after all assertions. */
  public static void main(String[] args) throws Exception {
    String[] scenarios = args.length == 0
        ? new String[] {"handoff", "fifo", "factory", "callbacks", "reserved", "shared", "stress"} : args;
    for (String scenario : scenarios) {
      switch (scenario) {
        case "handoff" -> { handoff(false); handoff(true); }
        case "fifo" -> fifo();
        case "factory" -> factory();
        case "callbacks" -> { callbacks(false); callbacks(true); }
        case "reserved" -> reserved();
        case "shared" -> shared();
        case "stress" -> stress();
        default -> throw new IllegalArgumentException("unknown scenario: " + scenario);
      }
    }
    System.out.println("CHECK_PASS cases=" + cases);
  }

  /** Accept either legal refund timing, then assert ownership conservation and close semantics. */
  private static void handoff(boolean closing) throws Exception {
    AtomicInteger made = new AtomicInteger(); Paused paused = new Paused();
    AsyncPermits pool = new AsyncPermits(1, () -> made.getAndIncrement() == 1 ? paused : new CompletableFuture<>());
    AutoCloseable publicPool = pool;
    AsyncPermits.Lease first = pool.acquire().join(); AutoCloseable publicLease = first;
    CompletableFuture<AsyncPermits.Lease> cancelled = pool.acquire(), next = pool.acquire();
    Thread release = new Thread(first::close); release.start(); await(paused.entered);
    require(cancelled.cancel(false), "C01_CANCEL_WINS");
    boolean witnessedBeforeClose = next.isDone() && !next.isCompletedExceptionally();
    if (closing) pool.close();
    paused.proceed.countDown(); release.join(4000);
    require(!release.isAlive(), "SCHEDULE");
    require(next.isDone(), "C02_HANDOFF_PROGRESS");
    if (closing && next.isCompletedExceptionally()) {
      System.out.println("LEGAL_OUTCOME deferred-refund queued-at-close");
    } else {
      if (closing && !witnessedBeforeClose) throw new IllegalStateException("UNRESOLVED_GRANT_ORDER");
      require(!next.isCompletedExceptionally(), "C03_ELIGIBLE_GRANT");
      AsyncPermits.Lease lease = next.join();
      require(lease != null && !next.cancel(false), "C04_DELIVERY_OWNERSHIP");
      require(pool.available() == 0, "C04_DELIVERY_OWNERSHIP");
      if (closing) System.out.println("LEGAL_OUTCOME pre-close-grant eager-refund");
      lease.close(); lease.close();
    }
    require(pool.available() == 1, "C05_CONSERVATION");
    pool.close(); require(pool.acquire().isCompletedExceptionally(), "C06_CLOSED_REJECTS");
  }

  /** FIFO excludes cancelled requests; only the oldest eligible waiter can acquire one permit. */
  private static void fifo() {
    AsyncPermits pool = new AsyncPermits(1); AsyncPermits.Lease held = pool.acquire().join();
    List<CompletableFuture<AsyncPermits.Lease>> queue = new ArrayList<>();
    for (int i = 0; i < 10; i++) queue.add(pool.acquire());
    queue.get(3).cancel(false); held.close();
    for (int i = 0; i < queue.size(); i++) if (i != 3) {
      require(queue.get(i).isDone() && !queue.get(i).isCompletedExceptionally(), "C07_FIFO");
      for (int j = i + 1; j < queue.size(); j++) if (j != 3) require(!queue.get(j).isDone(), "C07_FIFO");
      queue.get(i).join().close();
    }
    require(pool.available() == 1, "C05_CONSERVATION"); pool.close();
  }

  /** Observe pool state from another thread while client code executes, exposing a held lock. */
  private static void observe(AsyncPermits pool) {
    CompletableFuture<Integer> read = new CompletableFuture<>();
    Thread observer = new Thread(() -> read.complete(pool.available())); observer.setDaemon(true); observer.start();
    try { read.get(2, TimeUnit.SECONDS); }
    catch (Exception error) { throw new AssertionError("C08_CALLBACK_LOCK", error); }
  }

  /** The acquisition future factory is user code and must execute outside pool synchronization. */
  private static void factory() {
    AtomicReference<AsyncPermits> reference = new AtomicReference<>();
    AsyncPermits pool = new AsyncPermits(1, () -> { observe(reference.get()); return new CompletableFuture<>(); });
    reference.set(pool); pool.acquire().join().close(); require(pool.available() == 1, "C05_CONSERVATION");
  }

  /** Both successful and exceptional completion callbacks must permit cross-thread observation. */
  private static void callbacks(boolean closing) throws Exception {
    AsyncPermits pool = new AsyncPermits(1); AsyncPermits.Lease held = pool.acquire().join();
    CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
    CompletableFuture<Boolean> callback = next.handle((lease, error) -> {
      observe(pool); if (lease != null) lease.close(); return closing == (error != null);
    });
    if (closing) pool.close(); else held.close();
    try { require(callback.get(3, TimeUnit.SECONDS), "C09_COMPLETION_KIND"); }
    catch (java.util.concurrent.ExecutionException error) { throw new AssertionError("C08_CALLBACK_LOCK", error); }
    if (closing) held.close();
    require(pool.available() == 1, "C05_CONSERVATION");
  }

  /** A reservation selected before close survives delayed delivery; close never returns its lease. */
  private static void reserved() throws Exception {
    AtomicInteger made = new AtomicInteger(); Paused paused = new Paused();
    AsyncPermits pool = new AsyncPermits(1, () -> made.getAndIncrement() == 1 ? paused : new CompletableFuture<>());
    AsyncPermits.Lease held = pool.acquire().join(); CompletableFuture<AsyncPermits.Lease> next = pool.acquire();
    Thread release = new Thread(held::close); release.start(); await(paused.entered);
    pool.close(); require(!next.isDone(), "C10_RESERVED_SURVIVES");
    paused.proceed.countDown(); release.join(4000); require(!release.isAlive(), "SCHEDULE");
    require(next.isDone() && !next.isCompletedExceptionally(), "C10_RESERVED_SURVIVES");
    AsyncPermits.Lease lease = next.join();
    require(lease != null && !next.cancel(false) && pool.available() == 0, "C10_RESERVED_SURVIVES");
    lease.close(); require(pool.available() == 1, "C05_CONSERVATION");
  }

  /** Explore concurrent close on one shared lease, reporting all actor errors to the main thread. */
  private static void shared() throws Exception {
    for (int round = 0; round < 120; round++) {
      AsyncPermits pool = new AsyncPermits(1); AsyncPermits.Lease lease = pool.acquire().join();
      CyclicBarrier start = new CyclicBarrier(8); List<Thread> threads = new ArrayList<>();
      List<Throwable> errors = Collections.synchronizedList(new ArrayList<>());
      for (int i = 0; i < 8; i++) {
        Thread thread = new Thread(() -> {
          try { start.await(3, TimeUnit.SECONDS); lease.close(); }
          catch (Throwable error) { errors.add(error); }
        }); threads.add(thread); thread.start();
      }
      for (Thread thread : threads) { thread.join(4000); require(!thread.isAlive(), "SCHEDULE"); }
      require(errors.isEmpty(), "SCHEDULE"); require(pool.available() == 1, "C11_IDEMPOTENT_RETURN");
    }
  }

  /** Supplementary finite histories assert no simultaneous overgrant and complete final capacity. */
  private static void stress() throws Exception {
    AsyncPermits pool = new AsyncPermits(3); AtomicInteger active = new AtomicInteger(), maximum = new AtomicInteger();
    List<Thread> workers = new ArrayList<>(); List<Throwable> errors = Collections.synchronizedList(new ArrayList<>());
    for (int t = 0; t < 6; t++) {
      Thread worker = new Thread(() -> {
        try {
          for (int i = 0; i < 100; i++) {
            AsyncPermits.Lease lease = pool.acquire().get(3, TimeUnit.SECONDS);
            maximum.accumulateAndGet(active.incrementAndGet(), Math::max);
            Thread.yield(); active.decrementAndGet(); lease.close(); lease.close();
          }
        } catch (Throwable error) { errors.add(error); }
      }); workers.add(worker); worker.start();
    }
    for (Thread worker : workers) { worker.join(10000); require(!worker.isAlive(), "SCHEDULE"); }
    require(errors.isEmpty() && active.get() == 0 && maximum.get() <= 3 && pool.available() == 3, "C12_STRESS");
    pool.close();
  }
}
