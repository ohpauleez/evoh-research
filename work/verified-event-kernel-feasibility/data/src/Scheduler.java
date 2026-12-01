package vek;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/** Fixed-space event scheduler. Public boundary behavior is tested, not deductively proved. */
public final class Scheduler {
  /** Slot identity; generation prevents stale handles from affecting reuse. */
  public record Handle(int slot, long generation) {}

  /** Immutable descriptor observation, with no executable callback. */
  public record Event(Handle handle, long due, long sequence, int descriptor) {}

  /** Explicit normal schedule outcomes. */
  public sealed interface Scheduled permits Accepted, Rejected {}

  /** Successful insertion of one identity. */
  public record Accepted(Handle handle) implements Scheduled {}

  /** Rejection preserves all scheduler state. */
  public record Rejected(Reason reason) implements Scheduled {}

  /** Failure precedence is INVALID_TIME, CAPACITY, then EXHAUSTED. */
  public enum Reason {
    INVALID_TIME,
    CAPACITY,
    EXHAUSTED
  }

  /** Explicit dispatch outcomes avoid null sentinels. */
  public sealed interface Dispatch permits Delivered, Empty {}

  /** One removed event, not an external effect. */
  public record Delivered(Event event) implements Dispatch {}

  /** No pending event. */
  public record Empty() implements Dispatch {}

  /** Bounded-run terminal condition. */
  public enum Stop {
    EMPTY,
    HORIZON,
    STEP_LIMIT,
    INVALID
  }

  /** Immutable bounded trace. */
  public record Run(List<Event> trace, Stop stop) {}

  /** Read-only state used by differential checks, including identity counters. */
  public record Snapshot(long now, long nextSequence, List<Long> generations, List<Event> events) {}

  private final boolean[] pending;
  private final long[] due;
  private final long[] sequence;
  private final long[] generation;
  private final int[] descriptors;
  private final long counterLimit;
  private long nextSequence;
  private long now;

  /** Allocate fixed capacity 1..64, and positive counter limit; throws on programmer error. */
  public Scheduler(int capacity, long counterLimit) {
    if (capacity < 1 || capacity > 64 || counterLimit < 1) {
      throw new IllegalArgumentException("capacity/counter bound");
    }
    this.counterLimit = counterLimit;
    pending = new boolean[capacity];
    due = new long[capacity];
    sequence = new long[capacity];
    generation = new long[capacity];
    descriptors = new int[capacity];
  }

  /** Insert at/after now, rejecting atomically on invalid time, fullness or identity exhaustion. */
  public Scheduled scheduleAt(long time, int descriptor) {
    if (time < now) {
      return new Rejected(Reason.INVALID_TIME);
    }
    int free = -1;
    boolean hasFree = false;
    for (int i = 0; i < pending.length; i++) {
      if (!pending[i]) {
        hasFree = true;
        if (free < 0 && generation[i] < counterLimit) {
          free = i;
        }
      }
    }
    if (!hasFree) {
      return new Rejected(Reason.CAPACITY);
    }
    if (free < 0 || nextSequence == counterLimit) {
      return new Rejected(Reason.EXHAUSTED);
    }
    generation[free]++;
    sequence[free] = nextSequence++;
    due[free] = time;
    descriptors[free] = descriptor;
    pending[free] = true;
    return new Accepted(new Handle(free, generation[free]));
  }

  /** Cancel exactly a matching pending identity; all invalid/stale handles are harmless. */
  public boolean cancel(Handle handle) {
    if (handle == null || handle.slot() < 0 || handle.slot() >= pending.length) {
      return false;
    }
    int slot = handle.slot();
    if (!pending[slot] || generation[slot] != handle.generation()) {
      return false;
    }
    ArrayCore.remove(pending, slot);
    return true;
  }

  /** Remove earliest event and advance logical time; empty does not change any state. */
  public Dispatch dispatch() {
    int slot = ArrayCore.first(pending, due, sequence);
    if (slot < 0) {
      return new Empty();
    }
    Event event = event(slot);
    ArrayCore.remove(pending, slot);
    now = event.due();
    return new Delivered(event);
  }

  /** Run at most 1024 steps and only through the inclusive horizon; invalid/zero is atomic. */
  public Run run(long horizon, int steps) {
    if (horizon < now || steps < 0 || steps > 1024) {
      return new Run(List.of(), Stop.INVALID);
    }
    if (steps == 0) {
      return new Run(List.of(), Stop.STEP_LIMIT);
    }
    List<Event> trace = new ArrayList<>();
    for (int i = 0; i < steps; i++) {
      int next = ArrayCore.first(pending, due, sequence);
      if (next < 0) {
        return new Run(List.copyOf(trace), Stop.EMPTY);
      }
      if (due[next] > horizon) {
        return new Run(List.copyOf(trace), Stop.HORIZON);
      }
      trace.add(((Delivered) dispatch()).event());
    }
    int next = ArrayCore.first(pending, due, sequence);
    Stop stop = next < 0 ? Stop.EMPTY : due[next] > horizon ? Stop.HORIZON : Stop.STEP_LIMIT;
    return new Run(List.copyOf(trace), stop);
  }

  /** Return complete observable state without exposing owned mutable arrays. */
  public Snapshot snapshot() {
    List<Event> events = new ArrayList<>();
    List<Long> generations = new ArrayList<>();
    for (int i = 0; i < pending.length; i++) {
      generations.add(generation[i]);
      if (pending[i]) {
        events.add(event(i));
      }
    }
    events.sort(Comparator.comparingLong(Event::due).thenComparingLong(Event::sequence));
    return new Snapshot(now, nextSequence, List.copyOf(generations), List.copyOf(events));
  }

  /** Capture one owned slot; only called with an in-range pending slot. */
  private Event event(int slot) {
    assert slot >= 0 && slot < pending.length;
    assert pending[slot];
    return new Event(
        new Handle(slot, generation[slot]), due[slot], sequence[slot], descriptors[slot]);
  }
}
