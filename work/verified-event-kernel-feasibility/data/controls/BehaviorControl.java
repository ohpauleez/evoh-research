package vek;

/** Domain-derived concrete counterexamples executed against each deliberately wrong core. */
public final class BehaviorControl {
  /** Utility class. */
  private BehaviorControl() {}

  /** Run only the named counterexample; a correct candidate returns normally. */
  public static void main(String[] args) {
    if (args[0].equals("ordering")) {
      int result =
          ArrayCore.first(new boolean[] {true, true}, new long[] {1, 2}, new long[] {0, 1});
      if (result != 0) {
        throw new AssertionError("ordering");
      }
    } else {
      boolean[] pending = {true, true};
      ArrayCore.remove(pending, 0);
      if (pending[0] || !pending[1]) {
        throw new AssertionError("preservation");
      }
    }
  }
}
