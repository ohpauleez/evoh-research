package vek;

import java.util.List;

/** Deterministic application policy with explicit simulated outcomes; no external effects. */
public final class RetryDriver {
  /** Distinct application outcomes; scheduler stop reasons remain separate. */
  public enum Stop {
    SUCCESS,
    RETRY_LIMIT,
    DEADLINE,
    OUTCOMES_EXHAUSTED
  }

  /** Cleanup and trace observations are explicit integration evidence. */
  public record Result(Stop stop, int attempts, long now, int pending, List<Long> trace) {}

  /** Utility class. */
  private RetryDriver() {}

  /**
   * Retry at unit intervals up to 32 attempts, using caller-provided outcomes at each dispatch.
   * Deadline is inclusive. A failure at the last allowed attempt reports RETRY_LIMIT. A pending
   * retry beyond deadline is explicitly cancelled before return. Invalid inputs are programmer
   * errors.
   */
  public static Result run(List<Boolean> outcomes, int limit, long deadline) {
    if (outcomes == null
        || outcomes.size() > 32
        || outcomes.stream().anyMatch(java.util.Objects::isNull)
        || limit < 0
        || limit > 32
        || deadline < 0) {
      throw new IllegalArgumentException("bounded retry inputs");
    }
    Scheduler scheduler = new Scheduler(1, 64, 64);
    java.util.ArrayList<Long> trace = new java.util.ArrayList<>();
    int attempts = 0;
    Stop stop = Stop.RETRY_LIMIT;
    Scheduler.Handle pending = null;
    if (limit > 0 && !outcomes.isEmpty()) {
      pending = ((Scheduler.Accepted) scheduler.scheduleAt(0, 0)).handle();
    }
    if (limit > 0 && outcomes.isEmpty()) {
      stop = Stop.OUTCOMES_EXHAUSTED;
    }
    while (pending != null) {
      Scheduler.Run batch = scheduler.run(deadline, 1);
      if (batch.trace().isEmpty()) {
        stop = Stop.DEADLINE;
        break;
      }
      pending = null;
      attempts++;
      trace.add(scheduler.now());
      if (outcomes.get(attempts - 1)) {
        stop = Stop.SUCCESS;
        break;
      }
      if (attempts == limit) {
        stop = Stop.RETRY_LIMIT;
        break;
      }
      if (attempts == outcomes.size()) {
        stop = Stop.OUTCOMES_EXHAUSTED;
        break;
      }
      long now = scheduler.now();
      if (now == Long.MAX_VALUE) {
        stop = Stop.DEADLINE;
        break;
      }
      pending = ((Scheduler.Accepted) scheduler.scheduleAt(now + 1, attempts)).handle();
    }
    if (pending != null && !scheduler.cancel(pending)) {
      throw new AssertionError("cleanup");
    }
    return new Result(
        stop, attempts, scheduler.now(), scheduler.events().size(), List.copyOf(trace));
  }
}
