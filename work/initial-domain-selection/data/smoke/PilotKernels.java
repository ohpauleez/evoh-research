package evoh.pilot;

import java.util.Arrays;
import java.util.Collections;
import java.util.Objects;
import java.util.PriorityQueue;

/** Sequential pilot kernels. Preconditions are caller obligations, not parsed user input. */
public final class PilotKernels {
    /** Maximum elements accepted by a pilot call; excludes JVM-wide resource guarantees. */
    public static final int INPUT_MAX = 1_000_000;

    /** Utility class; no instances or shared mutable state. */
    private PilotKernels() {}

    /**
     * Returns the smallest k input integers in ascending order, retaining multiplicities.
     * Requires non-null input, length at most INPUT_MAX, and 0 <= k <= input.length.
     * Does not modify or retain input; returns a fresh array. Comparison cannot overflow.
     * Throws for programmer precondition violations; terminates after bounded heap operations.
     */
    public static int[] topK(int[] input, int k) {
        requireTopK(input, k);
        if (k == 0) {
            return new int[0];
        }
        PriorityQueue<Integer> heap = new PriorityQueue<>(k, Collections.reverseOrder());
        for (int i = 0; i < input.length; i++) {
            if (heap.size() < k) {
                heap.add(input[i]);
            } else if (input[i] < heap.element()) {
                heap.remove();
                heap.add(input[i]);
            }
            assert heap.size() <= k;
        }
        int[] result = new int[k];
        for (int i = k - 1; i >= 0; i--) {
            result[i] = heap.remove();
        }
        assert heap.isEmpty();
        return result;
    }

    /** Full-sort reference; same contract as topK, algorithmically distinct from the heap. */
    public static int[] topKReference(int[] input, int k) {
        requireTopK(input, k);
        int[] sorted = input.clone();
        Arrays.sort(sorted);
        return Arrays.copyOf(sorted, k);
    }

    /** Checks caller obligations before allocating; modifies nothing. */
    private static void requireTopK(int[] input, int k) {
        Objects.requireNonNull(input);
        if (input.length > INPUT_MAX || k < 0 || k > input.length) {
            throw new IllegalArgumentException("top-k precondition");
        }
    }

    /**
     * Canonical union of half-open intervals [start,end), sorted and nonempty.
     * Requires at most INPUT_MAX non-null pairs with start <= end; empty pairs contribute nothing.
     * Touching intervals merge. Input and its rows remain unchanged; output owns fresh rows.
     * Only comparisons of long endpoints are used, avoiding length/offset overflow.
     * Throws for programmer precondition violations. Sequential, bounded sort and scan.
     */
    public static long[][] union(long[][] input) {
        requireIntervals(input);
        long[][] sorted = new long[input.length][2];
        for (int i = 0; i < input.length; i++) {
            sorted[i] = input[i].clone();
        }
        Arrays.sort(sorted, (a, b) -> Long.compare(a[0], b[0]));
        long[][] result = new long[input.length][2];
        int count = 0;
        for (int i = 0; i < sorted.length; i++) {
            long start = sorted[i][0];
            long end = sorted[i][1];
            if (start == end) {
                continue;
            }
            if (count == 0 || start > result[count - 1][1]) {
                result[count++] = new long[] {start, end};
            } else {
                result[count - 1][1] = Math.max(result[count - 1][1], end);
            }
            assert count <= i + 1;
        }
        assert count <= input.length;
        return Arrays.copyOf(result, count);
    }

    /**
     * Independent quadratic coverage oracle: inspect every cell between distinct endpoints.
     * Same semantic contract as union; additionally requires at most 128 input intervals.
     * It never merges the input intervals directly and uses no endpoint subtraction.
     */
    public static long[][] unionReference(long[][] input) {
        requireIntervals(input);
        if (input.length > 128) {
            throw new IllegalArgumentException("oracle bound");
        }
        long[] endpoints = new long[input.length * 2];
        for (int i = 0; i < input.length; i++) {
            endpoints[2 * i] = input[i][0];
            endpoints[2 * i + 1] = input[i][1];
        }
        Arrays.sort(endpoints);
        long[][] result = new long[endpoints.length][2];
        int count = 0;
        for (int i = 0; i + 1 < endpoints.length; i++) {
            long left = endpoints[i];
            long right = endpoints[i + 1];
            if (left == right || !covered(input, left, right)) {
                continue;
            }
            if (count > 0 && result[count - 1][1] == left) {
                result[count - 1][1] = right;
            } else {
                result[count++] = new long[] {left, right};
            }
        }
        return Arrays.copyOf(result, count);
    }

    /** True iff an input interval covers the entire positive-length cell; modifies nothing. */
    private static boolean covered(long[][] input, long left, long right) {
        for (int i = 0; i < input.length; i++) {
            if (input[i][0] <= left && input[i][1] >= right) {
                return true;
            }
        }
        return false;
    }

    /** Checks row ownership-independent preconditions, including lengths and reversed endpoints. */
    private static void requireIntervals(long[][] input) {
        Objects.requireNonNull(input);
        if (input.length > INPUT_MAX) {
            throw new IllegalArgumentException("interval count");
        }
        for (int i = 0; i < input.length; i++) {
            Objects.requireNonNull(input[i]);
            if (input[i].length != 2 || input[i][0] > input[i][1]) {
                throw new IllegalArgumentException("interval precondition");
            }
        }
    }
}
