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
    if (from == lo[slot] && from < to && to <= hi[slot]) { lo[slot] = to; return size; }
    return -1;
  }
}
