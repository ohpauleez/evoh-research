package vek;

/** Sequential array transitions used directly by the scheduler; no external effects. */
public final class ArrayCore {
  /** Utility class; instances are unnecessary. */
  private ArrayCore() {}

  /*@ public normal_behavior
  @ requires pending.length == due.length && due.length == sequence.length;
  @ assignable \nothing;
  @ ensures -1 <= \result && \result < pending.length;
  @ ensures \result == -1 <==> (\forall int j; 0 <= j && j < pending.length; !pending[j]);
  @ ensures \result >= 0 ==> pending[\result];
  @ ensures \result >= 0 ==> (\forall int j; 0 <= j && j < pending.length && pending[j];
  @     due[\result] < due[j] || (due[\result] == due[j] && sequence[\result] <= sequence[j]));
  @*/
  public static int first(boolean[] pending, long[] due, long[] sequence) {
    int best = -1;
    /*@ loop_invariant 0 <= i && i <= pending.length;
    @ loop_invariant -1 <= best && best < i;
    @ loop_invariant best == -1 <==> (\forall int j; 0 <= j && j < i; !pending[j]);
    @ loop_invariant best >= 0 ==> pending[best];
    @ loop_invariant best >= 0 ==> (\forall int j; 0 <= j && j < i && pending[j];
    @     due[best] < due[j] || (due[best] == due[j] && sequence[best] <= sequence[j]));
    @ loop_writes i, best;
    @ decreases pending.length - i;
    @*/
    for (int i = 0; i < pending.length; i++) {
      if (pending[i]
          && (best == -1
              || due[i] < due[best]
              || (due[i] == due[best] && sequence[i] < sequence[best]))) {
        best = i;
      }
    }
    return best;
  }

  /*@ public normal_behavior
  @ requires 0 <= slot && slot < pending.length && pending[slot];
  @ assignable pending[slot];
  @ ensures !pending[slot];
  @ ensures (\forall int j; 0 <= j && j < pending.length && j != slot;
  @     pending[j] == \old(pending[j]));
  @*/
  public static void remove(boolean[] pending, int slot) {
    pending[slot] = false;
  }
}
