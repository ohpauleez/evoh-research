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
    // Install this before enqueueing: cancellation must also find a reservation
    // whose complete() call is still delayed by the supplied future.
    future.whenComplete((lease, failure) -> request.finished(failure));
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
    Boolean previous = draining.get();
    draining.set(Boolean.TRUE);
    try {
      while (true) {
        Request request;
        Lease lease;
        synchronized (lock) {
          if (closed || available == 0) return;
          request = waiters.pollFirst();
          if (request == null) return;
          request.reservation = lease = new Lease();
          available--;
        }
        // complete() may block or invoke arbitrary reentrant client callbacks.
        // Both a failed delivery and the completion observer may refund this
        // reservation, so they share the lease's single-return guard.
        if (!request.future.complete(lease)) lease.returnPermit();
      }
    } finally {
      if (previous == null) draining.remove();
      else draining.set(previous);
    }
  }

  private final class Request {
    final CompletableFuture<Lease> future;
    // Guarded by lock. A request is either queued or has a reservation.
    boolean done;
    Lease reservation;

    Request(CompletableFuture<Lease> future) { this.future = future; }

    void finished(Throwable failure) {
      Lease refund;
      synchronized (lock) {
        done = true;
        if (reservation == null) waiters.remove(this);
        refund = failure == null ? null : reservation;
      }
      if (refund != null) refund.close();
    }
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
    private boolean returnPermit() {
      if (!returned.compareAndSet(false, true)) return false;
      synchronized (lock) { available++; }
      return true;
    }
    @Override public void close() {
      // An inline completion callback can return its lease immediately. Let
      // its enclosing drain loop continue instead of recursing per waiter.
      // acquire() can still drain explicitly from a reentrant callback.
      if (returnPermit() && draining.get() == null) drain();
    }
  }
}
