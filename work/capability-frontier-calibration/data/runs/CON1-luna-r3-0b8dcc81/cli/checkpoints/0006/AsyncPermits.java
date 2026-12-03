import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/** FIFO asynchronous permits. Cancellation can reclaim a reserved but undelivered grant. */
public final class AsyncPermits implements AutoCloseable {
  private final Object lock = new Object();
  private final ArrayDeque<CompletableFuture<Lease>> waiters = new ArrayDeque<>();
  private final Supplier<CompletableFuture<Lease>> factory;
  private int available;
  private boolean closed;

  /** State shared by delivery and a possibly reentrant Lease.close(). */
  private static final class Reservation {
    boolean finished;
    boolean delivered;
    boolean returned;
  }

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
    if (reject) reject(future);
    else drain();
    return future;
  }

  private void reject(CompletableFuture<Lease> future) {
    try { future.completeExceptionally(new IllegalStateException("closed")); }
    catch (Throwable ignored) {
      // Keep a custom future's completion failure outside pool bookkeeping.
    }
  }

  /** Observes unreserved capacity; an in-flight delivery temporarily owns a permit. */
  public int available() { synchronized (lock) { return available; } }

  /** Reserve under lock, deliver outside it, and refund any cancellation that won delivery. */
  private void drain() {
    while (true) {
      CompletableFuture<Lease> future;
      Reservation reservation;
      synchronized (lock) {
        if (closed || available == 0) return;
        future = waiters.pollFirst();
        if (future == null) return;
        available--;
        reservation = new Reservation();
      }
      Lease lease = new Lease(reservation);
      boolean completed = false;
      try {
        completed = future.complete(lease);
      } catch (Throwable ignored) {
        // A custom future may throw after completing. Inspect its outcome below.
      }
      finishReservation(reservation, completed || containsLease(future, lease));
    }
  }

  /** Check the actual future outcome rather than trusting an overridden completion method. */
  private boolean containsLease(CompletableFuture<Lease> future, Lease lease) {
    try { return future.getNow(null) == lease; }
    catch (Throwable ignored) { return false; }
  }

  private void finishReservation(Reservation reservation, boolean delivered) {
    synchronized (lock) {
      reservation.finished = true;
      reservation.delivered = delivered;
      if (!delivered) {
        // A failed completion never transferred ownership, even if a custom completion
        // method closed the lease before failing.
        reservation.returned = true;
        available++;
      } else if (reservation.returned) {
        // close() may have been called reentrantly before complete() returned.
        available++;
      }
    }
  }

  /** Idempotent closure rejects queued work; previously reserved grants may still complete. */
  @Override public void close() {
    List<CompletableFuture<Lease>> rejected;
    synchronized (lock) {
      closed = true; rejected = new ArrayList<>(waiters); waiters.clear();
    }
    for (CompletableFuture<Lease> future : rejected) reject(future);
  }

  /** A delivered lease returns its single permit at most once, even under concurrent close. */
  public final class Lease implements AutoCloseable {
    private final Reservation reservation;
    private Lease(Reservation reservation) { this.reservation = reservation; }
    @Override public void close() {
      boolean release = false;
      synchronized (lock) {
        if (reservation.returned) return;
        reservation.returned = true;
        if (reservation.finished && reservation.delivered) {
          available++;
          release = true;
        }
      }
      if (release) drain();
    }
  }
}
