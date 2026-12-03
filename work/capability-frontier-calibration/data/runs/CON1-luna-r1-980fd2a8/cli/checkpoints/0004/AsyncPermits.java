import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CancellationException;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Supplier;

/** FIFO asynchronous permits. Cancellation can reclaim a reserved but undelivered grant. */
public final class AsyncPermits implements AutoCloseable {
  private enum State { NEW, QUEUED, RESERVED, DELIVERED, CANCELLED, REJECTED, FINISHED }

  private final Object lock = new Object();
  private final ArrayDeque<Request> waiters = new ArrayDeque<>();
  private final Supplier<CompletableFuture<Lease>> factory;
  private int available;
  private boolean closed;
  private boolean draining;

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

    // Observe cancellation independently of delivery. In particular, a custom future may
    // pause in complete(lease) after cancellation has already won its completion race.
    future.whenComplete((lease, failure) -> cancellationObserved(request, failure));

    boolean reject;
    synchronized (lock) {
      reject = closed;
      if (reject) {
        if (request.state != State.CANCELLED) request.state = State.REJECTED;
      } else if (request.state != State.CANCELLED) {
        request.state = State.QUEUED;
        waiters.addLast(request);
      }
    }
    if (reject) future.completeExceptionally(new IllegalStateException("closed"));
    else drain();
    return future;
  }

  /** Reports permits not currently reserved, including after closure. */
  public int available() { synchronized (lock) { return available; } }

  private void cancellationObserved(Request request, Throwable failure) {
    if (!(failure instanceof CancellationException)) return;

    boolean shouldDrain = false;
    synchronized (lock) {
      switch (request.state) {
        case NEW, QUEUED -> request.state = State.CANCELLED;
        case RESERVED -> {
          request.state = State.CANCELLED;
          shouldDrain = refundLocked(request);
        }
        default -> { }
      }
    }
    if (shouldDrain) drain();
  }

  /** Reserve in FIFO order under lock; invoke each future outside it. */
  private void drain() {
    synchronized (lock) {
      if (draining) return;
      draining = true;
    }
    while (true) {
      Request request;
      Lease lease;
      synchronized (lock) {
        if (closed || available == 0) {
          draining = false;
          return;
        }
        do { request = waiters.pollFirst(); }
        while (request != null && request.state != State.QUEUED);
        if (request == null) {
          draining = false;
          return;
        }

        available--;
        request.state = State.RESERVED;
        request.held = true;
        lease = new Lease(request);
        request.lease = lease;
      }

      boolean completed = false;
      try {
        completed = request.future.complete(lease);
      } catch (Throwable ignored) {
        // A supplied future may fail its completion method. The reservation still has to
        // be returned; a future that cannot complete remains the factory's responsibility.
      }

      synchronized (lock) {
        if (completed) {
          if (request.state == State.RESERVED) request.state = State.DELIVERED;
        } else {
          if (request.state == State.RESERVED) request.state = State.FINISHED;
          refundLocked(request);
        }
      }
    }
  }

  /** Caller holds lock. Returns true if capacity was actually restored. */
  private boolean refundLocked(Request request) {
    if (!request.held) return false;
    request.held = false;
    available++;
    return true;
  }

  /** Atomically stop new reservations and reject all still-queued requests. */
  @Override public void close() {
    List<Request> rejected = new ArrayList<>();
    synchronized (lock) {
      if (closed) return;
      closed = true;
      while (!waiters.isEmpty()) {
        Request request = waiters.removeFirst();
        if (request.state == State.QUEUED) {
          request.state = State.REJECTED;
          rejected.add(request);
        }
      }
    }
    for (Request request : rejected)
      request.future.completeExceptionally(new IllegalStateException("closed"));
  }

  private final class Request {
    final CompletableFuture<Lease> future;
    State state = State.NEW;
    boolean held;
    Lease lease;

    Request(CompletableFuture<Lease> future) { this.future = future; }
  }

  /** A delivered lease returns its single permit at most once, even under concurrent close. */
  public final class Lease implements AutoCloseable {
    private final Request request;
    private final AtomicBoolean returned = new AtomicBoolean();

    private Lease(Request request) { this.request = request; }

    @Override public void close() {
      if (!returned.compareAndSet(false, true)) return;
      boolean shouldDrain;
      synchronized (lock) { shouldDrain = refundLocked(request); }
      if (shouldDrain) drain();
    }
  }
}
