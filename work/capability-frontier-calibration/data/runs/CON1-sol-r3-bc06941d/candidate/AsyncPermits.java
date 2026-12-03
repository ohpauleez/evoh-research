import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Supplier;

/** FIFO asynchronous permits. Cancellation can reclaim a reserved but undelivered grant. */
public final class AsyncPermits implements AutoCloseable {
  private final Object lock = new Object();
  private final ArrayDeque<Request> waiters = new ArrayDeque<>();
  private final Supplier<CompletableFuture<Lease>> factory;
  // Reentrant returns are handled by the current drain's next iteration. Other
  // threads can still reserve and deliver while this thread is in user code.
  private final ThreadLocal<Boolean> draining = new ThreadLocal<>();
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
    Request request = new Request(future);
    future.whenComplete((value, failure) -> {
      Lease refund;
      synchronized (lock) {
        request.done = true;
        refund = failure == null ? null : request.reservation;
      }
      if (refund != null) refund.close();
    });
    boolean reject;
    synchronized (lock) {
      reject = closed;
      if (!reject && !request.done) waiters.addLast(request);
    }
    if (reject) future.completeExceptionally(new IllegalStateException("closed"));
    else drain();
    return future;
  }

  /** Observes unreserved capacity; an in-flight delivery temporarily owns a permit. */
  public int available() { synchronized (lock) { return available; } }

  /** Reserve under lock, deliver outside it, and refund any cancellation that won delivery. */
  private void drain() {
    if (Boolean.TRUE.equals(draining.get())) return;
    draining.set(true);
    try {
      while (true) {
        Request request;
        Lease lease;
        synchronized (lock) {
          if (closed || available == 0) return;
          do { request = waiters.pollFirst(); } while (request != null && request.done);
          if (request == null) return;
          lease = new Lease();
          request.reservation = lease;
          available--;
        }
        // The cancellation observer and a failed completion both return this
        // same one-shot lease. A late failure cannot return its replacement.
        if (!request.future.complete(lease)) lease.close();
      }
    } finally {
      draining.remove();
    }
  }

  private final class Request {
    final CompletableFuture<Lease> future;
    // Guarded by lock, including the race between observation and enqueueing.
    boolean done;
    Lease reservation;
    Request(CompletableFuture<Lease> future) { this.future = future; }
  }

  /** Idempotent closure rejects queued work; previously reserved grants may still complete. */
  @Override public void close() {
    List<Request> rejected;
    synchronized (lock) {
      closed = true; rejected = new ArrayList<>(waiters); waiters.clear();
    }
    for (Request request : rejected)
      request.future.completeExceptionally(new IllegalStateException("closed"));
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
