import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Random;

/** Independently constructs list results before comparing arrays and unchanged rejection state. */
public final class Check {
  public static void main(String[] args) {
    Random random = new Random(1983147); int cases = 0;
    for (int trial = 0; trial < 4000; trial++) {
      int capacity = 1 + random.nextInt(8), size = 1 + random.nextInt(capacity), slot = random.nextInt(size);
      long[] lo = new long[capacity], hi = new long[capacity];
      for (int i = 0; i < size; i++) { lo[i] = i * 20L; hi[i] = lo[i] + 10; }
      if (trial % 7 == 0) { lo[size-1] = Long.MAX_VALUE - 10; hi[size-1] = Long.MAX_VALUE; }
      long from = lo[slot] + random.nextInt(13) - 1, to = hi[slot] - random.nextInt(13) + 1;
      if (trial % 5 == 0) { from = lo[slot]; to = hi[slot]; }
      if (trial % 5 == 1) from = lo[slot];
      if (trial % 5 == 2) to = hi[slot];
      long[] beforeLo = lo.clone(), beforeHi = hi.clone();
      List<long[]> expected = new ArrayList<>();
      boolean reject = from < lo[slot] || to > hi[slot] || from >= to;
      for (int i = 0; i < size; i++) {
        if (i != slot || reject) expected.add(new long[] {lo[i], hi[i]});
        else {
          if (lo[i] < from) expected.add(new long[] {lo[i], from});
          if (to < hi[i]) expected.add(new long[] {to, hi[i]});
        }
      }
      reject |= expected.size() > capacity;
      int result = Reservation.reserveAt(lo, hi, size, slot, from, to);
      if (reject) {
        if (result != -1 || !Arrays.equals(lo, beforeLo) || !Arrays.equals(hi, beforeHi)) throw new AssertionError("atomic rejection " + trial);
      } else {
        if (result != expected.size()) throw new AssertionError("size " + trial);
        for (int i = 0; i < result; i++)
          if (lo[i] != expected.get(i)[0] || hi[i] != expected.get(i)[1]) throw new AssertionError("coverage/order " + trial);
        for (int i = Math.max(size, result); i < capacity; i++)
          if (lo[i] != beforeLo[i] || hi[i] != beforeHi[i]) throw new AssertionError("unused frame");
      }
      cases++;
    }
    System.out.println("CHECK_PASS cases=" + cases);
  }
}
