package vek;

import static org.junit.jupiter.api.Assertions.*;

import java.util.List;
import org.junit.jupiter.api.Test;

/** Explicit application scenarios are tested-only; these are not a held-out T05 evaluator. */
class RetryTest {
  @Test
  void explicitOutcomesAndCleanup() {
    assertEquals(
        new RetryDriver.Result(RetryDriver.Stop.SUCCESS, 3, 2, 0, List.of(0L, 1L, 2L)),
        RetryDriver.run(List.of(false, false, true), 5, 2));
    assertEquals(
        RetryDriver.Stop.RETRY_LIMIT, RetryDriver.run(List.of(false, false), 2, 10).stop());
    assertEquals(
        RetryDriver.Stop.OUTCOMES_EXHAUSTED, RetryDriver.run(List.of(false), 3, 10).stop());
    assertEquals(RetryDriver.Stop.OUTCOMES_EXHAUSTED, RetryDriver.run(List.of(), 3, 10).stop());
    assertEquals(
        new RetryDriver.Result(RetryDriver.Stop.RETRY_LIMIT, 0, 0, 0, List.of()),
        RetryDriver.run(List.of(true), 0, 10));
    RetryDriver.Result deadline = RetryDriver.run(List.of(false, true), 3, 0);
    assertEquals(RetryDriver.Stop.DEADLINE, deadline.stop());
    assertEquals(1, deadline.attempts());
    assertEquals(0, deadline.pending());
    assertEquals(
        RetryDriver.Stop.SUCCESS, RetryDriver.run(List.of(true), 1, Long.MAX_VALUE).stop());
  }
}
