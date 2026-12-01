package vek;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Objects;

/** Modern owner-scoped API over the deductively checked state machine; wrapper is tested. */
public final class Scheduler {
  /** Opaque identity value; clients cannot construct or inspect slot/generation representations. */
  public static final class Handle {
    private final StateKernel owner;
    private final int slot;
    private final long generation;

    /** Only this API creates supported handles; tests may forge invalid stamps reflectively. */
    private Handle(StateKernel owner, int slot, long generation) {
      this.owner = owner;
      this.slot = slot;
      this.generation = generation;
    }

    /** Identity is owner-qualified; no identity equality is implied across scheduler instances. */
    @Override
    public boolean equals(Object other) {
      return other instanceof Handle h
          && owner == h.owner
          && slot == h.slot
          && generation == h.generation;
    }

    /** Hash identity consistently without exposing its representation. */
    @Override
    public int hashCode() {
      return Objects.hash(System.identityHashCode(owner), slot, generation);
    }
  }

  /** Expected schedule outcomes, in contract-defined rejection precedence. */
  public enum Status {
    ACCEPTED,
    INVALID_TIME,
    CAPACITY,
    EXHAUSTED
  }

  /** Expected failures and success cannot contain contradictory status/handle combinations. */
  public sealed interface Scheduled permits Accepted, Rejected {}

  /** Successful scheduling carries a non-null opaque identity. */
  public record Accepted(Handle handle) implements Scheduled {
    public Accepted {
      Objects.requireNonNull(handle);
    }
  }

  /** Rejection has no handle; ACCEPTED is not a rejection reason. */
  public record Rejected(Status reason) implements Scheduled {
    public Rejected {
      Objects.requireNonNull(reason);
      if (reason == Status.ACCEPTED) {
        throw new IllegalArgumentException("not a rejection");
      }
    }
  }

  /** Read-only externally meaningful event; contains no slot diagnostic. */
  public record Event(Handle handle, long due, long order, int descriptor) {}

  /** Empty is ordinary absence, represented explicitly rather than by null. */
  public sealed interface Dispatch permits Delivered, Empty {}

  /** Exactly one removed event. */
  public record Delivered(Event event) implements Dispatch {
    public Delivered {
      Objects.requireNonNull(event);
    }
  }

  /** No event was removed. */
  public enum Empty implements Dispatch {
    INSTANCE
  }

  /** Stop reasons for bounded execution; zero steps always reports STEP_LIMIT. */
  public enum Stop {
    EMPTY,
    HORIZON,
    STEP_LIMIT,
    INVALID
  }

  /** Immutable bounded dispatch trace. */
  public record Run(List<Event> trace, Stop stop) {}

  /** Implementation-only deep snapshot for atomicity diagnostics, not semantic comparison. */
  record Diagnostic(
      long now,
      long next,
      String pending,
      String due,
      String order,
      String generation,
      String values) {}

  private final StateKernel core;

  /** Allocate a bounded instance; malformed configuration is programmer error. */
  public Scheduler(int capacity, long sequenceLimit, long generationLimit) {
    if (capacity < 1 || capacity > 64 || sequenceLimit < 1 || generationLimit < 1) {
      throw new IllegalArgumentException("capacity/identity limits");
    }
    core = new StateKernel(capacity, sequenceLimit, generationLimit);
  }

  /** Schedule atomically at/after current time; no arbitrary action is invoked. */
  public Scheduled scheduleAt(long due, int descriptor) {
    int slot = core.scheduleAt(due, descriptor);
    Status status =
        switch (slot) {
          case -1 -> Status.INVALID_TIME;
          case -2 -> Status.CAPACITY;
          case -3 -> Status.EXHAUSTED;
          default -> Status.ACCEPTED;
        };
    return slot < 0 ? new Rejected(status) : new Accepted(handle(slot));
  }

  /** Only a matching live owner-qualified identity may be removed. */
  public boolean cancel(Handle handle) {
    return handle != null && core.cancel(handle.owner, handle.slot, handle.generation);
  }

  /** Dispatch one minimum pending event or explicit Empty; never execute external code. */
  public Dispatch dispatch() {
    int slot = core.dispatch();
    return slot < 0 ? Empty.INSTANCE : new Delivered(event(slot));
  }

  /** Bounded inclusive-horizon runner; invalid/zero input does not mutate any state. */
  public Run run(long horizon, int steps) {
    if (horizon < core.currentTime() || steps < 0 || steps > 1024) {
      return new Run(List.of(), Stop.INVALID);
    }
    if (steps == 0) {
      return new Run(List.of(), Stop.STEP_LIMIT);
    }
    List<Event> trace = new ArrayList<>();
    for (int i = 0; i < steps; i++) {
      Stop stop = stopAt(horizon);
      if (stop != null) {
        return new Run(List.copyOf(trace), stop);
      }
      trace.add(((Delivered) dispatch()).event());
    }
    Stop stop = stopAt(horizon);
    return new Run(List.copyOf(trace), stop == null ? Stop.STEP_LIMIT : stop);
  }

  /** Current logical time; no clock source is read. */
  public long now() {
    return core.currentTime();
  }

  /** Pending semantic observations in dispatch order; no mutable storage escapes. */
  public List<Event> events() {
    List<Event> events = new ArrayList<>();
    for (int i = 0; i < core.capacity(); i++) {
      if (core.isPending(i)) {
        events.add(event(i));
      }
    }
    events.sort(Comparator.comparingLong(Event::due).thenComparingLong(Event::order));
    return java.util.Collections.unmodifiableList(new ArrayList<>(events));
  }

  /** Deep immutable diagnostics for before/after rejection checks only. */
  Diagnostic diagnostic() {
    List<Boolean> pending = new ArrayList<>();
    List<Long> due = new ArrayList<>();
    List<Long> order = new ArrayList<>();
    List<Long> generation = new ArrayList<>();
    List<Integer> values = new ArrayList<>();
    for (int i = 0; i < core.capacity(); i++) {
      pending.add(core.isPending(i));
      due.add(core.dueAt(i));
      order.add(core.orderAt(i));
      generation.add(core.generationAt(i));
      values.add(core.valueAt(i));
    }
    return new Diagnostic(
        core.currentTime(),
        core.issuedCount(),
        pending.toString(),
        due.toString(),
        order.toString(),
        generation.toString(),
        values.toString());
  }

  /** A nonnull stop excludes dispatch; equality with horizon remains eligible. */
  private Stop stopAt(long horizon) {
    int slot = core.minimum();
    if (slot < 0) {
      return Stop.EMPTY;
    }
    return core.dueAt(slot) > horizon ? Stop.HORIZON : null;
  }

  /** Capture metadata retained after dispatch; slot is known in range. */
  private Event event(int slot) {
    return new Event(handle(slot), core.dueAt(slot), core.orderAt(slot), core.valueAt(slot));
  }

  /** Mint a value for the current generation, including a just-dispatched event observation. */
  private Handle handle(int slot) {
    return new Handle(core, slot, core.generationAt(slot));
  }
}
