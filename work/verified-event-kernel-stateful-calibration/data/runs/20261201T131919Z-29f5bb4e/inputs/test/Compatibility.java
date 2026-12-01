package vek;

import java.util.List;

/** JDK 25 public-API execution, in addition to the complete JDK 21 suite. */
public final class Compatibility {
  private Compatibility() {}

  public static void main(String[] args) {
    RetryDriver.Result result = RetryDriver.run(List.of(false, true), 3, 1);
    if (result.stop() != RetryDriver.Stop.SUCCESS
        || result.attempts() != 2
        || result.pending() != 0) {
      throw new AssertionError("modern API compatibility");
    }
    System.out.println("JDK 25 public API PASS");
  }
}
