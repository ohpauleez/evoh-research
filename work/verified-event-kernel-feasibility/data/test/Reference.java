package vek;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import vek.Scheduler.Accepted;
import vek.Scheduler.Delivered;
import vek.Scheduler.Dispatch;
import vek.Scheduler.Empty;
import vek.Scheduler.Event;
import vek.Scheduler.Handle;
import vek.Scheduler.Reason;
import vek.Scheduler.Rejected;
import vek.Scheduler.Run;
import vek.Scheduler.Scheduled;
import vek.Scheduler.Snapshot;
import vek.Scheduler.Stop;

/** Independently derived sorted-list model; shares immutable observation types, not algorithms. */
final class Reference {
  private final int capacity;
  private final long limit;
  private final List<Long> generations;
  private final List<Event> queue = new ArrayList<>();
  private long clock;
  private long issued;

  /** Construct a bounded empty model. */
  Reference(int capacity, long limit) {
    this.capacity = capacity;
    this.limit = limit;
    generations = new ArrayList<>();
    for (int i = 0; i < capacity; i++) {
      generations.add(0L);
    }
  }

  /** Reject before inserting; identity allocation follows the declared lowest-free policy. */
  Scheduled scheduleAt(long time, int descriptor) {
    if (time < clock) {
      return new Rejected(Reason.INVALID_TIME);
    }
    if (queue.size() == capacity) {
      return new Rejected(Reason.CAPACITY);
    }
    if (issued >= limit) {
      return new Rejected(Reason.EXHAUSTED);
    }
    for (int slot = 0; slot < capacity; slot++) {
      final int selected = slot;
      if (queue.stream().noneMatch(e -> e.handle().slot() == selected)
          && generations.get(slot) < limit) {
        long generation = generations.get(slot) + 1;
        Handle handle = new Handle(slot, generation);
        generations.set(slot, generation);
        queue.add(new Event(handle, time, issued++, descriptor));
        queue.sort(Comparator.comparingLong(Event::due).thenComparingLong(Event::sequence));
        return new Accepted(handle);
      }
    }
    return new Rejected(Reason.EXHAUSTED);
  }

  /** List membership by full identity, not a copied slot implementation. */
  boolean cancel(Handle handle) {
    return queue.removeIf(e -> e.handle().equals(handle));
  }

  /** Sorted head is the next pending event. */
  Dispatch dispatch() {
    if (queue.isEmpty()) {
      return new Empty();
    }
    Event first = queue.removeFirst();
    clock = first.due();
    return new Delivered(first);
  }

  /** Independently express stop precedence over list head and accumulated count. */
  Run run(long horizon, int steps) {
    if (horizon < clock || steps < 0 || steps > 1024) {
      return new Run(List.of(), Stop.INVALID);
    }
    if (steps == 0) {
      return new Run(List.of(), Stop.STEP_LIMIT);
    }
    List<Event> trace = new ArrayList<>();
    while (true) {
      Stop stop =
          queue.isEmpty()
              ? Stop.EMPTY
              : queue.getFirst().due() > horizon
                  ? Stop.HORIZON
                  : trace.size() == steps ? Stop.STEP_LIMIT : null;
      if (stop != null) {
        return new Run(List.copyOf(trace), stop);
      }
      trace.add(((Delivered) dispatch()).event());
    }
  }

  /** Deeply immutable complete comparable observation. */
  Snapshot snapshot() {
    return new Snapshot(clock, issued, List.copyOf(generations), List.copyOf(queue));
  }
}
