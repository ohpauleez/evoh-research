package vek;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/**
 * Sorted-list semantic oracle; tickets are monotonically issued model identities, not slot handles.
 */
final class Reference {
  /** Model-owned identity; never compared directly with candidate handles. */
  record Ticket(Reference owner, long id) {}

  /** Resource is private allocator accounting, excluded from semantic observations. */
  record Entry(Ticket ticket, int resource, long due, long order, int value) {}

  record Scheduled(Scheduler.Status status, Ticket ticket) {}

  record Run(List<Entry> trace, Scheduler.Stop stop) {}

  private final List<Entry> queue = new ArrayList<>();
  private final long[] uses;
  private final long sequences;
  private final long generations;
  private long issued;
  private long clock;

  /** Fixed resource policy and independent wear/issuance budgets. */
  Reference(int capacity, long sequences, long generations) {
    uses = new long[capacity];
    this.sequences = sequences;
    this.generations = generations;
  }

  /** Declarative sorted-list insertion; rejects before changing any model state. */
  Scheduled schedule(long due, int value) {
    if (due < clock) {
      return new Scheduled(Scheduler.Status.INVALID_TIME, null);
    }
    if (queue.size() == uses.length) {
      return new Scheduled(Scheduler.Status.CAPACITY, null);
    }
    if (issued == sequences) {
      return new Scheduled(Scheduler.Status.EXHAUSTED, null);
    }
    for (int i = 0; i < uses.length; i++) {
      final int resource = i;
      if (uses[i] < generations && queue.stream().noneMatch(e -> e.resource() == resource)) {
        Ticket ticket = new Ticket(this, issued);
        queue.add(new Entry(ticket, i, due, issued++, value));
        uses[i]++;
        queue.sort(Comparator.comparingLong(Entry::due).thenComparingLong(Entry::order));
        return new Scheduled(Scheduler.Status.ACCEPTED, ticket);
      }
    }
    return new Scheduled(Scheduler.Status.EXHAUSTED, null);
  }

  /** Identity membership, not generation/slot condition copied from the candidate. */
  boolean cancel(Ticket ticket) {
    return queue.removeIf(e -> e.ticket().equals(ticket));
  }

  /** Head removal is independent of the candidate's field-array minimum scan. */
  Entry dispatch() {
    if (queue.isEmpty()) {
      return null;
    }
    Entry event = queue.removeFirst();
    clock = event.due();
    return event;
  }

  /** Contract precedence expressed as a list-head state machine. */
  Run run(long horizon, int steps) {
    if (horizon < clock || steps < 0 || steps > 1024) {
      return new Run(List.of(), Scheduler.Stop.INVALID);
    }
    if (steps == 0) {
      return new Run(List.of(), Scheduler.Stop.STEP_LIMIT);
    }
    List<Entry> trace = new ArrayList<>();
    while (true) {
      Scheduler.Stop stop =
          queue.isEmpty()
              ? Scheduler.Stop.EMPTY
              : queue.getFirst().due() > horizon
                  ? Scheduler.Stop.HORIZON
                  : trace.size() == steps ? Scheduler.Stop.STEP_LIMIT : null;
      if (stop != null) {
        return new Run(List.copyOf(trace), stop);
      }
      trace.add(dispatch());
    }
  }

  /** Public-semantic projections only; resource wear is not a shared identity scheme. */
  long now() {
    return clock;
  }

  List<Entry> events() {
    return List.copyOf(queue);
  }
}
