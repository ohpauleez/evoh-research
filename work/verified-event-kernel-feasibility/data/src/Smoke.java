package vek;

/** Small public-API retry/deadline scenario; simulations invoke no external callbacks. */
public final class Smoke {
  /** Utility class. */
  private Smoke() {}

  /** Simulate a retry that succeeds on its third attempt within an inclusive deadline. */
  public static int retries(int limit, long deadline) {
    if (limit < 0 || limit > 32 || deadline < 0) {
      throw new IllegalArgumentException("bounded retry inputs");
    }
    Scheduler scheduler = new Scheduler(1, Long.MAX_VALUE);
    int attempts = 0;
    if (limit > 0) {
      scheduler.scheduleAt(0, 0);
    }
    while (attempts < limit) {
      Scheduler.Run run = scheduler.run(deadline, 1);
      if (run.trace().isEmpty()) {
        break;
      }
      attempts++;
      if (attempts == 3 || attempts == limit) {
        break;
      }
      long now = scheduler.snapshot().now();
      if (now == Long.MAX_VALUE) {
        break;
      }
      scheduler.scheduleAt(now + 1, attempts);
    }
    return attempts;
  }

  /** Throw independently of -ea if any expected integration endpoint is wrong. */
  public static void main(String[] args) {
    if (retries(5, 2) != 3 || retries(5, 0) != 1 || retries(0, 100) != 0 || retries(2, 10) != 2) {
      throw new AssertionError("retry/deadline bound");
    }
    System.out.println("retry/deadline endpoints PASS");
  }
}
