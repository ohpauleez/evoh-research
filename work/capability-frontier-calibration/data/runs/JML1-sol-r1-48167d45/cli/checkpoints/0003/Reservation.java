/** Sequential fixed-capacity sorted free-interval surgery, with explicit rejection atomicity. */
public final class Reservation {
  private Reservation() {}

  /*@ public normal_behavior
    @ requires lo != null && hi != null && lo != hi;
    @ requires lo.length == hi.length && lo.length <= 64;
    @ requires 0 <= size && size <= lo.length && 0 <= slot && slot < size;
    @ assignable lo[*], hi[*];
    @ ensures (\result == -1) <==>
    @   (from < \old(lo[slot]) || to > \old(hi[slot]) || from >= to ||
    @    (from > \old(lo[slot]) && to < \old(hi[slot]) && size == lo.length));
    @ ensures \result == -1 ==> (\forall int k; 0 <= k && k < lo.length;
    @     lo[k] == \old(lo[k]) && hi[k] == \old(hi[k]));
    @ ensures \result != -1 ==> \result == size +
    @   ((from == \old(lo[slot]) && to == \old(hi[slot])) ? -1 :
    @    ((from > \old(lo[slot]) && to < \old(hi[slot])) ? 1 : 0));
    @ ensures \result != -1 ==> (\forall int k; 0 <= k && k < lo.length;
    @   (from == \old(lo[slot]) && to == \old(hi[slot])) ?
    @     ((slot <= k && k < size - 1) ?
    @       (lo[k] == \old(lo[k+1]) && hi[k] == \old(hi[k+1])) :
    @       (lo[k] == \old(lo[k]) && hi[k] == \old(hi[k]))) :
    @   (from > \old(lo[slot]) && to < \old(hi[slot])) ?
    @     (k == slot ? (lo[k] == \old(lo[k]) && hi[k] == from) :
    @      k == slot + 1 ? (lo[k] == to && hi[k] == \old(hi[slot])) :
    @      (slot + 1 < k && k <= size) ?
    @        (lo[k] == \old(lo[k-1]) && hi[k] == \old(hi[k-1])) :
    @        (lo[k] == \old(lo[k]) && hi[k] == \old(hi[k]))) :
    @     (lo[k] == ((k == slot && from == \old(lo[slot])) ? to : \old(lo[k])) &&
    @      hi[k] == ((k == slot && to == \old(hi[slot])) ? from : \old(hi[k]))));
    @ ensures \result != -1 ==> 0 <= \result && \result <= lo.length;
    @ ensures \result != -1 &&
    @   (\forall int k; 0 <= k && k < size; 0 <= \old(lo[k]) && \old(lo[k]) < \old(hi[k]))
    @   ==> (\forall int k; 0 <= k && k < \result; 0 <= lo[k] && lo[k] < hi[k]);
    @ ensures \result != -1 &&
    @   (\forall int k; 0 <= k && k < size-1; \old(hi[k]) < \old(lo[k+1]))
    @   ==> (\forall int k; 0 <= k && k < \result-1; hi[k] < lo[k+1]);
    @*/
  public static int reserveAt(long[] lo, long[] hi, int size, int slot, long from, long to) {
    final long start = lo[slot];
    final long end = hi[slot];
    if (from < start || to > end || from >= to ||
        (from > start && to < end && size == lo.length)) {
      return -1;
    }
    if (from == start && to == end) {
      /*@ loop_invariant slot <= i && i <= size - 1;
        @ loop_invariant (\forall int k; 0 <= k && k < lo.length;
        @   lo[k] == ((slot <= k && k < i) ? \old(lo[k+1]) : \old(lo[k])));
        @ loop_invariant (\forall int k; 0 <= k && k < hi.length;
        @   hi[k] == ((slot <= k && k < i) ? \old(hi[k+1]) : \old(hi[k])));
        @ loop_writes i, lo[*], hi[*];
        @ decreases size - 1 - i;
        @*/
      for (int i = slot; i < size - 1; i++) {
        lo[i] = lo[i+1];
        hi[i] = hi[i+1];
      }
      return size - 1;
    }
    if (from == start) {
      lo[slot] = to;
      return size;
    }
    if (to == end) {
      hi[slot] = from;
      return size;
    }
    /*@ loop_invariant slot + 1 <= i && i <= size;
      @ loop_invariant (\forall int k; 0 <= k && k < lo.length;
      @   lo[k] == ((i < k && k <= size) ? \old(lo[k-1]) : \old(lo[k])));
      @ loop_invariant (\forall int k; 0 <= k && k < hi.length;
      @   hi[k] == ((i < k && k <= size) ? \old(hi[k-1]) : \old(hi[k])));
      @ loop_writes i, lo[*], hi[*];
      @ decreases i - slot - 1;
      @*/
    for (int i = size; i > slot + 1; i--) {
      lo[i] = lo[i-1];
      hi[i] = hi[i-1];
    }
    hi[slot] = from;
    lo[slot+1] = to;
    hi[slot+1] = end;
    return size + 1;
  }
}
