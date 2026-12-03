import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Supplier;

/** FIFO asynchronous permits. Cancellation can reclaim a reserved but undelivered grant. */
public final class AsyncPermits implements AutoCloseable {
  private final Object lock = new Object();
  private final ArrayDeque<CompletableFuture<Lease>> waiters = new ArrayDeque<>();
  private final Supplier<CompletableFuture<Lease>> factory;
  private int available;
  private boolean closed;

  /** limit must be positive; each acquisition uses a fresh uncompleted future from factory. */
  public AsyncPermits(int limit, Supplier<CompletableFuture<Lease>> factory) {
    if (limit <= 0 || factory == null) throw new IllegalArgumentException();
    available = limit; this.factory = factory;
  }
  /** Creates an ordinary pool with positive capacity. */
  public AsyncPermits(int limit) { this(limit, CompletableFuture::new); }

  /** Enqueues in lock order; callbacks and factory code never run under the internal lock. */
  public CompletableFuture<Lease> acquire() {
    CompletableFuture<Lease> future = factory.get();
    boolean reject;
    synchronized (lock) { reject = closed; if (!reject) waiters.addLast(future); }
    if (reject) future.completeExceptionally(new IllegalStateException("closed"));
    else drain();
    return future;
  }

  /** Observes unreserved capacity; an in-flight delivery temporarily owns a permit. */
  public int available() { synchronized (lock) { return available; } }

  /** Reserve under lock, deliver outside it, and refund any cancellation that won delivery. */
  private void drain() {
    while (true) {
      CompletableFuture<Lease> future;
      synchronized (lock) {
        if (closed || available == 0) return;
        do { future = waiters.pollFirst(); } while (future != null && future.isCancelled());
        if (future == null) return;
        available--;
      }
      Lease lease = new Lease();
      boolean completed;
      synchronized (lock) { completed = future.complete(lease); }
      if (!completed) {
        // This lease was never delivered, so no client can close it or return the permit.
        // Delivery no longer owns a queued request.
      }
    }
  }

  /** Idempotent closure rejects queued work; previously reserved grants may still complete. */
  @Override public void close() {
    List<CompletableFuture<Lease>> rejected;
    synchronized (lock) {
      closed = true; rejected = new ArrayList<>(waiters); waiters.clear();
    }
    for (CompletableFuture<Lease> future : rejected)
      future.completeExceptionally(new IllegalStateException("closed"));
  }

  /** A delivered lease returns its single permit at most once, even under concurrent close. */
  public final class Lease implements AutoCloseable {
    private final AtomicBoolean returned = new AtomicBoolean();
    private Lease() {}
    @Override public void close() {
      if (!returned.compareAndSet(false, true)) return;
      synchronized (lock) { available++; }
      drain();
    }
  }
}
