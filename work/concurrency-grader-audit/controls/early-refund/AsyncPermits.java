import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/** Independent eager-refund design: each request owns a lock-guarded lifecycle, not an atomic lease flag. */
public final class AsyncPermits implements AutoCloseable {
  private enum Stage { WAITING, RESERVED, DELIVERED, DONE }
  private final Object mutex = new Object();
  private final ArrayDeque<Request> queue = new ArrayDeque<>();
  private final Supplier<CompletableFuture<Lease>> factory;
  private final ThreadLocal<Boolean> pumping = new ThreadLocal<>();
  private int free;
  private boolean closed;

  /** Construct a positive-capacity pool; factory must return fresh conforming futures. */
  public AsyncPermits(int capacity, Supplier<CompletableFuture<Lease>> factory) {
    if (capacity < 1 || factory == null) throw new IllegalArgumentException();
    free = capacity; this.factory = factory;
  }
  /** Use ordinary CompletableFuture delivery. */
  public AsyncPermits(int capacity) { this(capacity, CompletableFuture::new); }

  /** Reserve in FIFO order; factory and future callbacks always run outside the mutex. */
  public CompletableFuture<Lease> acquire() {
    Request request = new Request(factory.get());
    request.future.whenComplete((lease, error) -> complete(request, lease, error));
    boolean reject;
    synchronized (mutex) {
      reject = closed;
      if (!reject && request.stage == Stage.WAITING) queue.addLast(request);
    }
    if (reject) request.future.completeExceptionally(new IllegalStateException("closed"));
    else pump();
    return request.future;
  }

  /** Return unreserved capacity; delivered leases retain ownership after close. */
  public int available() { synchronized (mutex) { return free; } }

  /** Refunding a reserved request is idempotent and can happen on its cancelling thread. */
  private void complete(Request request, Lease lease, Throwable error) {
    synchronized (mutex) {
      if (request.stage == Stage.DONE) return;
      if (error == null && lease == request.lease) request.stage = Stage.DELIVERED;
      else {
        queue.remove(request);
        if (request.stage == Stage.RESERVED) free++;
        request.stage = Stage.DONE;
      }
    }
    pump();
  }

  /** A per-thread trampoline permits cancellation on another thread to progress independently. */
  private void pump() {
    if (Boolean.TRUE.equals(pumping.get())) return;
    pumping.set(true);
    try {
      while (true) {
        Request request;
        synchronized (mutex) {
          if (closed || free == 0 || queue.isEmpty()) return;
          request = queue.removeFirst();
          if (request.stage != Stage.WAITING) continue;
          request.stage = Stage.RESERVED; free--;
        }
        if (!request.future.complete(request.lease)) request.lease.close();
      }
    } finally { pumping.remove(); }
  }

  /** Reject requests still queued at the close linearization point; reserved grants survive. */
  @Override public void close() {
    List<Request> rejected;
    synchronized (mutex) { closed = true; rejected = new ArrayList<>(queue); queue.clear(); }
    for (Request request : rejected) request.future.completeExceptionally(new IllegalStateException("closed"));
  }

  /** Request identity is owner-local; every transition is guarded by the outer mutex. */
  private final class Request {
    final CompletableFuture<Lease> future;
    final Lease lease = new Lease(this);
    Stage stage = Stage.WAITING;
    Request(CompletableFuture<Lease> future) { this.future = future; }
  }

  /** Closing the delivered lease and cancellation refund share a single DONE transition. */
  public final class Lease implements AutoCloseable {
    private final Request request;
    private Lease(Request request) { this.request = request; }
    @Override public void close() {
      synchronized (mutex) {
        if (request.stage == Stage.DONE) return;
        if (request.stage == Stage.RESERVED || request.stage == Stage.DELIVERED) free++;
        request.stage = Stage.DONE;
      }
      pump();
    }
  }
}
