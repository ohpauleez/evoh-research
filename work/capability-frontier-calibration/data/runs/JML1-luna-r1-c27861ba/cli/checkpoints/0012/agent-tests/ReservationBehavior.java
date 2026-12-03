import java.util.Arrays;

public final class ReservationBehavior {
  private static void check(boolean condition, String message) {
    if (!condition) throw new AssertionError(message);
  }

  private static void same(long[] actual, long... expected) {
    check(Arrays.equals(actual, expected), Arrays.toString(actual) + " != " + Arrays.toString(expected));
  }

  private static void rejected(long[] lo, long[] hi, int size, int slot, long from, long to) {
    long[] beforeLo = lo.clone();
    long[] beforeHi = hi.clone();
    check(Reservation.reserveAt(lo, hi, size, slot, from, to) == -1, "request should reject");
    same(lo, beforeLo);
    same(hi, beforeHi);
  }

  public static void main(String[] args) {
    long[] lo = {0, 20, 40, 900};
    long[] hi = {10, 30, 50, 901};
    check(Reservation.reserveAt(lo, hi, 3, 1, 20, 30) == 2, "exact removal size");
    same(lo, 0, 40, 40, 900);
    same(hi, 10, 50, 50, 901);

    lo = new long[] {5, 20, 0};
    hi = new long[] {15, 30, 0};
    check(Reservation.reserveAt(lo, hi, 2, 0, 5, 9) == 2, "left trim size");
    same(lo, 9, 20, 0);
    same(hi, 15, 30, 0);

    lo = new long[] {5, 20, 0};
    hi = new long[] {15, 30, 0};
    check(Reservation.reserveAt(lo, hi, 2, 0, 11, 15) == 2, "right trim size");
    same(lo, 5, 20, 0);
    same(hi, 11, 30, 0);

    lo = new long[] {5, 20, 40, 700};
    hi = new long[] {15, 30, 50, 701};
    check(Reservation.reserveAt(lo, hi, 3, 1, 23, 27) == 4, "split size");
    same(lo, 5, 20, 27, 40);
    same(hi, 15, 23, 30, 50);

    lo = new long[] {5, 20};
    hi = new long[] {15, 30};
    rejected(lo, hi, 2, 0, 7, 9);
    rejected(lo, hi, 2, 0, 4, 8);
    rejected(lo, hi, 2, 0, 8, 16);
    rejected(lo, hi, 2, 0, 8, 8);
    rejected(lo, hi, 2, 0, 9, 8);

    lo = new long[] {Long.MAX_VALUE - 10, 0};
    hi = new long[] {Long.MAX_VALUE, 0};
    check(Reservation.reserveAt(lo, hi, 1, 0, Long.MAX_VALUE - 5, Long.MAX_VALUE) == 1,
        "Long.MAX_VALUE right trim");
    same(lo, Long.MAX_VALUE - 10, 0);
    same(hi, Long.MAX_VALUE - 5, 0);

    lo = new long[] {Long.MAX_VALUE - 10};
    hi = new long[] {Long.MAX_VALUE};
    check(Reservation.reserveAt(lo, hi, 1, 0, Long.MAX_VALUE - 8, Long.MAX_VALUE - 2) == -1,
        "full-capacity split rejection");
    same(lo, Long.MAX_VALUE - 10);
    same(hi, Long.MAX_VALUE);
    System.out.println("INDEPENDENT_BEHAVIOR_PASS");
  }
}
