import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionException;
import java.util.function.Supplier;

/** FIFO asynchronous permits. Cancellation can reclaim a reserved but undelivered grant. */
public final class AsyncPermits implements AutoCloseable {
  private final Object lock = new Object();
  private final ArrayDeque<Request> waiters = new ArrayDeque<>();
  private final Supplier<CompletableFuture<Lease>> factory;
  // Trampoline synchronous returns without serializing deliveries on different threads.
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
    future.whenComplete((lease, failure) -> request.finished(lease, failure));
    boolean reject;
    synchronized (lock) {
      reject = closed;
      if (!reject && !request.finished) {
        request.queued = true;
        waiters.addLast(request);
      }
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
        synchronized (lock) {
          if (closed || available == 0) return;
          request = waiters.pollFirst();
          if (request == null) return;
          request.queued = false;
          request.reserved = true;
          available--;
        }
        boolean completed = false;
        try {
          completed = request.future.complete(request.lease);
        } finally {
          // A completion override may lose to cancellation, or even throw after
          // publishing the lease. Inspect the outcome outside the pool lock:
          // an already published lease still belongs to its recipient.
          if (!completed && !request.delivered()) request.lease.close();
        }
      }
    } finally {
      draining.remove();
    }
  }

  private final class Request {
    final CompletableFuture<Lease> future;
    final Lease lease = new Lease(this);
    // All mutable request/lease state is guarded by lock.
    boolean queued;
    boolean finished;
    boolean reserved;
    boolean returned;

    Request(CompletableFuture<Lease> future) { this.future = future; }

    void finished(Lease value, Throwable failure) {
      boolean refund = false;
      synchronized (lock) {
        finished = true;
        if (queued) {
          waiters.remove(this);
          queued = false;
        }
        if (failure != null || value != lease) {
          returned = true;
          if (reserved) {
            reserved = false;
            available++;
            refund = true;
          }
        }
      }
      if (refund) drain();
    }

    boolean delivered() {
      try {
        return future.getNow(null) == lease;
      } catch (CompletionException | java.util.concurrent.CancellationException failure) {
        return false;
      }
    }
  }

  /** Idempotent closure rejects queued work; previously reserved grants may still complete. */
  @Override public void close() {
    List<Request> rejected;
    synchronized (lock) {
      closed = true; rejected = new ArrayList<>(waiters); waiters.clear();
      for (Request request : rejected) request.queued = false;
    }
    for (Request request : rejected)
      request.future.completeExceptionally(new IllegalStateException("closed"));
  }

  /** A delivered lease returns its single permit at most once, even under concurrent close. */
  public final class Lease implements AutoCloseable {
    private final Request request;
    private Lease(Request request) { this.request = request; }
    @Override public void close() {
      synchronized (lock) {
        if (request.returned) return;
        request.returned = true;
        if (!request.reserved) return;
        request.reserved = false;
        available++;
      }
      drain();
    }
  }
}
