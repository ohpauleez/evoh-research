import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Random;

/** Independent list-subtraction oracle; run with the supplied JDK. */
public final class ReservationBehavior {
  private static long checks;
  private static final long[] outcomes = new long[4]; // reject, remove, trim, split

  private static void check(long[] originalLo, long[] originalHi, int size,
                            int slot, long from, long to) {
    long[] lo = originalLo.clone();
    long[] hi = originalHi.clone();
    long[] expectedLo = originalLo.clone();
    long[] expectedHi = originalHi.clone();
    List<long[]> remaining = new ArrayList<>();
    int expectedSize = -1;
    if (originalLo[slot] <= from && from < to && to <= originalHi[slot]) {
      for (int k = 0; k < size; k++) {
        if (k != slot) {
          remaining.add(new long[] {originalLo[k], originalHi[k]});
        } else {
          if (originalLo[k] < from) remaining.add(new long[] {originalLo[k], from});
          if (to < originalHi[k]) remaining.add(new long[] {to, originalHi[k]});
        }
      }
      if (remaining.size() <= lo.length) {
        expectedSize = remaining.size();
        for (int k = 0; k < expectedSize; k++) {
          expectedLo[k] = remaining.get(k)[0];
          expectedHi[k] = remaining.get(k)[1];
        }
      }
    }
    int actualSize = Reservation.reserveAt(lo, hi, size, slot, from, to);
    if (actualSize != expectedSize || !Arrays.equals(lo, expectedLo)
        || !Arrays.equals(hi, expectedHi)) {
      throw new AssertionError("size=" + size + " slot=" + slot + " request=["
          + from + "," + to + ") capacity=" + lo.length
          + " originalLo=" + Arrays.toString(originalLo)
          + " originalHi=" + Arrays.toString(originalHi)
          + " expectedSize=" + expectedSize + " actualSize=" + actualSize
          + " expectedLo=" + Arrays.toString(expectedLo) + " actualLo=" + Arrays.toString(lo)
          + " expectedHi=" + Arrays.toString(expectedHi) + " actualHi=" + Arrays.toString(hi));
    }
    checks++;
    outcomes[expectedSize == -1 ? 0 : expectedSize < size ? 1 : expectedSize == size ? 2 : 3]++;
  }

  private static long[] suffix(int capacity, long seed) {
    long[] values = new long[capacity];
    for (int k = 0; k < capacity; k++) values[k] = seed + k;
    return values;
  }

  public static void main(String[] args) {
    // Every nonempty strictly separated interval list with endpoints in [0,8].
    for (int mask = 1; mask < (1 << 9); mask++) {
      int count = Integer.bitCount(mask);
      if ((count & 1) != 0) continue;
      int size = count / 2;
      for (int capacity = size; capacity <= 6; capacity++) {
        long[] lo = suffix(capacity, Long.MIN_VALUE);
        long[] hi = suffix(capacity, Long.MAX_VALUE - 64);
        int index = 0;
        for (int endpoint = 0; endpoint <= 8; endpoint++) {
          if ((mask & (1 << endpoint)) != 0) {
            if ((index & 1) == 0) lo[index / 2] = endpoint;
            else hi[index / 2] = endpoint;
            index++;
          }
        }
        for (int slot = 0; slot < size; slot++) {
          for (long from = -1; from <= 10; from++) {
            for (long to = -1; to <= 10; to++) check(lo, hi, size, slot, from, to);
          }
        }
      }
    }

    // Capacity limit, first/middle/last slots, and extreme long endpoints.
    long[] endpoints = {Long.MIN_VALUE, -1, 0, 1, 2, Long.MAX_VALUE - 2,
                        Long.MAX_VALUE - 1, Long.MAX_VALUE};
    for (int capacity : new int[] {1, 2, 3, 63, 64}) {
      for (int size = 1; size <= capacity; size++) {
        long[] lo = suffix(capacity, Long.MIN_VALUE);
        long[] hi = suffix(capacity, Long.MAX_VALUE - 64);
        for (int k = 0; k < size; k++) {
          lo[k] = 4L * k;
          hi[k] = 4L * k + 3;
        }
        hi[size - 1] = Long.MAX_VALUE;
        for (int slot = 0; slot < size; slot++) {
          for (long from : endpoints) {
            for (long to : endpoints) check(lo, hi, size, slot, from, to);
          }
          long left = lo[slot], right = hi[slot];
          check(lo, hi, size, slot, left, right);
          check(lo, hi, size, slot, left, left + 1);
          check(lo, hi, size, slot, right - 1, right);
          check(lo, hi, size, slot, left + 1, right - 1);
        }
      }
    }

    Random random = new Random(0x5EED);
    for (int trial = 0; trial < 20000; trial++) {
      int capacity = 1 + random.nextInt(64);
      int size = 1 + random.nextInt(capacity);
      int slot = random.nextInt(size);
      long[] lo = new long[capacity], hi = new long[capacity];
      long cursor = random.nextInt(10);
      for (int k = 0; k < capacity; k++) {
        if (k < size) {
          lo[k] = cursor;
          hi[k] = cursor + 2 + random.nextInt(100);
          cursor = hi[k] + 1 + random.nextInt(10);
        } else {
          lo[k] = random.nextLong();
          hi[k] = random.nextLong();
        }
      }
      long left = lo[slot], right = hi[slot];
      check(lo, hi, size, slot, left, right);
      check(lo, hi, size, slot, left, right - 1);
      check(lo, hi, size, slot, left + 1, right);
      check(lo, hi, size, slot, left + 1, right - 1);
      check(lo, hi, size, slot, left - 1, right);
      check(lo, hi, size, slot, left, right + 1);
      check(lo, hi, size, slot, left, left);
      check(lo, hi, size, slot, right, left);
      check(lo, hi, size, slot, random.nextLong(), random.nextLong());

      // The public preconditions also permit arbitrary populated cell contents.
      for (int k = 0; k < capacity; k++) {
        lo[k] = random.nextLong();
        hi[k] = random.nextLong();
      }
      check(lo, hi, size, slot, lo[slot], hi[slot]);
      check(lo, hi, size, slot, random.nextLong(), random.nextLong());
    }
    for (long count : outcomes) if (count == 0) throw new AssertionError("Missing outcome");
    System.out.println("BEHAVIOR_PASS: " + checks + " cases; reject/remove/trim/split="
        + Arrays.toString(outcomes));
  }
}
