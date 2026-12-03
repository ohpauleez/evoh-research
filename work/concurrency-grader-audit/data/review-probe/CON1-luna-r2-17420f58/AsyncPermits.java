import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/** FIFO asynchronous permits. Cancellation can reclaim a reserved but undelivered grant. */
public final class AsyncPermits implements AutoCloseable {
  private final Object lock = new Object();
  private final ArrayDeque<Request> waiters = new ArrayDeque<>();
  private final Supplier<CompletableFuture<Lease>> factory;
  private final ThreadLocal<Boolean> draining = ThreadLocal.withInitial(() -> false);
  private int available;
  private boolean closed;

  /** limit must be positive; each acquisition uses a fresh uncompleted future from factory. */
  public AsyncPermits(int limit, Supplier<CompletableFuture<Lease>> factory) {
    if (limit <= 0 || factory == null) throw new IllegalArgumentException();
    available = limit;
    this.factory = factory;
  }

  /** Creates an ordinary pool with positive capacity. */
  public AsyncPermits(int limit) { this(limit, CompletableFuture::new); }

  /** Enqueues in lock order; callbacks and factory code never run under the internal lock. */
  public CompletableFuture<Lease> acquire() {
    CompletableFuture<Lease> future = factory.get();
    Request request = new Request(future);
    // Install the observer before enqueueing, without invoking future code under the lock.
    future.whenComplete((lease, failure) -> completed(request, failure == null));

    boolean reject;
    synchronized (lock) {
      reject = closed;
      if (!reject && !request.finished) waiters.addLast(request);
    }
    if (reject) future.completeExceptionally(new IllegalStateException("closed"));
    else drain();
    return future;
  }

  /** Observes unreserved capacity; an in-flight delivery temporarily owns a permit. */
  public int available() { synchronized (lock) { return available; } }

  /**
   * Reserves in FIFO order under the pool lock, then delivers outside it. A thread-local
   * reentrancy guard lets completion callbacks return permits without recursively draining;
   * the active drain will observe those returns on its next iteration.
   */
  private void drain() {
    if (draining.get()) return;
    draining.set(true);
    try {
      while (true) {
        Request request;
        Lease lease;
        synchronized (lock) {
          if (closed || available == 0) return;
          do { request = waiters.pollFirst(); }
          while (request != null && request.finished);
          if (request == null) return;

          available--;
          lease = new Lease();
          request.lease = lease;
        }

        try {
          request.future.complete(lease);
        } catch (Throwable failure) {
          // A custom future may fail during delivery. Such a reservation was not delivered.
          completed(request, false);
          try { request.future.completeExceptionally(failure); }
          catch (Throwable ignored) { /* The reservation has already been reclaimed. */ }
        }
      }
    } finally {
      draining.remove();
    }
  }

  /** Completes the accounting for a future exactly once. */
  private void completed(Request request, boolean success) {
    boolean returnedPermit = false;
    synchronized (lock) {
      if (request.finished) return;
      request.finished = true;
      Lease lease = request.lease;
      if (lease != null) {
        lease.settled = true;
        if (success) {
          lease.delivered = true;
          if (lease.closeRequested) {
            available++;
            returnedPermit = true;
          }
        } else {
          available++;
          returnedPermit = true;
        }
      }
    }
    if (returnedPermit) drain();
  }

  /** Idempotent closure rejects queued work; previously reserved grants may still complete. */
  @Override public void close() {
    List<Request> rejected = new ArrayList<>();
    synchronized (lock) {
      closed = true;
      while (!waiters.isEmpty()) rejected.add(waiters.removeFirst());
    }
    for (Request request : rejected)
      request.future.completeExceptionally(new IllegalStateException("closed"));
  }

  private final class Request {
    final CompletableFuture<Lease> future;
    boolean finished;
    Lease lease;

    Request(CompletableFuture<Lease> future) { this.future = future; }
  }

  /** A delivered lease returns its single permit at most once, even under concurrent close. */
  public final class Lease implements AutoCloseable {
    private boolean closeRequested;
    private boolean settled;
    private boolean delivered;

    private Lease() {}

    @Override public void close() {
      boolean returnPermit = false;
      synchronized (lock) {
        if (closeRequested) return;
        closeRequested = true;
        if (settled && delivered) {
          available++;
          returnPermit = true;
        }
      }
      if (returnPermit) drain();
    }
  }
}
