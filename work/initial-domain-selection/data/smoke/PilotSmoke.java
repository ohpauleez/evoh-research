package evoh.pilot;

import java.util.Arrays;
import java.util.Random;

/** Development-only differential/metamorphic checks and a representative CPU driver. */
public final class PilotSmoke {
    /** Candidate boundary: caller-owned input, fresh exact top-k output, no mutation. */
    @FunctionalInterface
    private interface TopK {
        /** Same pre/postconditions as PilotKernels.topK. */
        int[] apply(int[] values, int k);
    }

    /** Candidate boundary: exact canonical union and independently owned output rows. */
    @FunctionalInterface
    private interface Union {
        /** Same pre/postconditions as PilotKernels.union. */
        long[][] apply(long[][] intervals);
    }
    /** No instances; all state is invocation-local. */
    private PilotSmoke() {}

    /** Checks the frozen development seed only; throws AssertionError on a contract mismatch. */
    public static void main(String[] args) {
        if (args.length == 1 && args[0].equals("driver")) {
            driver();
            return;
        }
        Random random = new Random(20261129L);
        checkTopK(new int[0], 0);
        checkTopK(new int[] {Integer.MAX_VALUE, Integer.MIN_VALUE, 0, 0}, 3);
        checkTopK(new int[] {4, 4, 4}, 2);
        checkUnion(new long[0][2]);
        checkUnion(new long[][] {{0, 1}, {1, 2}, {1, 1}, {0, 1}});
        checkUnion(new long[][] {{Long.MIN_VALUE, 0}, {0, Long.MAX_VALUE}});
        checkUnion(new long[][] {{-10, 10}, {-2, 2}, {20, 30}});
        for (int trial = 0; trial < 100; trial++) {
            int[] values = new int[random.nextInt(64)];
            for (int i = 0; i < values.length; i++) {
                values[i] = random.nextInt(101) - 50;
            }
            int k = random.nextInt(values.length + 1);
            checkTopK(values, k);
            reverse(values);
            checkTopK(values, k);
            long[][] intervals = new long[random.nextInt(20)][2];
            for (int i = 0; i < intervals.length; i++) {
                long a = random.nextInt(41) - 20;
                long b = random.nextInt(41) - 20;
                intervals[i] = new long[] {Math.min(a, b), Math.max(a, b)};
            }
            checkUnion(intervals);
        }
        checkInvalidCalls();
        checkNegativeControls();
        System.out.println("{\"seed\":20261129,\"random_cases_per_workload\":100,"
                + "\"edge_cases_topk\":3,\"edge_cases_union\":4,"
                + "\"metamorphic\":\"permutation,union-idempotence,duplicates\","
                + "\"negative_controls_rejected\":6,\"status\":\"PASS\"}");
    }

    /** Checks exact sorted multiplicity, input preservation, and result ownership. */
    private static void checkTopK(int[] values, int k) {
        checkTopK(PilotKernels::topK, values, k);
    }

    /** Full checker entry for any candidate, including intentionally broken ones. */
    private static void checkTopK(TopK candidate, int[] values, int k) {
        int[] before = values.clone();
        int[] expected = PilotKernels.topKReference(before, k);
        int[] actual = candidate.apply(values, k);
        require(Arrays.equals(actual, expected), "top-k equality");
        require(Arrays.equals(values, before), "top-k input changed");
        require(actual != values, "top-k alias");
    }

    /** Checks exact coverage against the independent oracle, idempotence, and duplicate invariance. */
    private static void checkUnion(long[][] intervals) {
        checkUnion(PilotKernels::union, intervals);
    }

    /** Full differential/ownership/metamorphic entry used for all union candidates. */
    private static void checkUnion(Union candidate, long[][] intervals) {
        long[][] before = new long[intervals.length][2];
        long[][] doubled = new long[intervals.length * 2][2];
        for (int i = 0; i < intervals.length; i++) {
            before[i] = intervals[i].clone();
            doubled[i] = intervals[i].clone();
            doubled[intervals.length + i] = intervals[i].clone();
        }
        long[][] expected = PilotKernels.unionReference(before);
        long[][] actual = candidate.apply(intervals);
        require(Arrays.deepEquals(actual, expected), "union equality");
        require(Arrays.deepEquals(before, intervals), "union input changed");
        require(Arrays.deepEquals(actual, candidate.apply(actual)), "union idempotence");
        require(Arrays.deepEquals(actual, candidate.apply(doubled)), "union duplicates");
        for (int i = 0; i < actual.length; i++) {
            require(actual[i][0] < actual[i][1], "empty output interval");
            if (i > 0) {
                require(actual[i - 1][1] < actual[i][0], "noncanonical union");
            }
            for (int j = 0; j < intervals.length; j++) {
                require(actual[i] != intervals[j], "union row alias");
            }
        }
    }

    /** Invalid programmer calls must fail; valid calls must not require wrapping arithmetic. */
    private static void checkInvalidCalls() {
        boolean rejectedK = false;
        try {
            PilotKernels.topK(new int[] {1}, 2);
        } catch (IllegalArgumentException expected) {
            rejectedK = true;
        }
        boolean rejectedInterval = false;
        try {
            PilotKernels.union(new long[][] {{2, 1}});
        } catch (IllegalArgumentException expected) {
            rejectedInterval = true;
        }
        require(rejectedK && rejectedInterval, "invalid caller inputs accepted");
    }

    /** Broken implementations must fail inside the same full checker used by valid candidates. */
    private static void checkNegativeControls() {
        reject("topk-drops-duplicates", "top-k equality",
                () -> checkTopK((a, k) -> Arrays.stream(a).distinct().sorted().limit(k).toArray(),
                        new int[] {2, 2, 3}, 2));
        reject("topk-mutates-input", "top-k input changed",
                () -> checkTopK((a, k) -> {
                    int[] result = PilotKernels.topKReference(a, k);
                    a[0] = 77;
                    return result;
                }, new int[] {1, 2}, 1));
        reject("topk-aliases-input", "top-k alias",
                () -> checkTopK((a, k) -> a, new int[] {1, 2}, 2));
        reject("union-keeps-touching", "union equality",
                () -> checkUnion(a -> new long[][] {a[0].clone(), a[1].clone()},
                        new long[][] {{0, 1}, {1, 2}}));
        reject("union-endpoint-off-by-one", "union equality",
                () -> checkUnion(a -> new long[][] {{a[0][0], a[0][1] - 1}},
                        new long[][] {{0, 2}}));
        reject("union-keeps-empty", "union equality",
                () -> checkUnion(a -> new long[][] {a[0].clone()}, new long[][] {{1, 1}}));
    }

    /** Reject only an intended assertion; exceptions or a different failure do not count. */
    private static void reject(String name, String expectedCheck, Runnable check) {
        try {
            check.run();
        } catch (AssertionError failure) {
            require(expectedCheck.equals(failure.getMessage()), "unexpected rejection for " + name);
            System.out.println("{\"negative_control\":\"" + name + "\",\"rejected_by\":\""
                    + expectedCheck + "\"}");
            return;
        }
        throw new AssertionError("broken implementation accepted: " + name);
    }

    /** Deterministic representative pipeline; outputs a checksum, not a speedup claim. */
    private static void driver() {
        Random random = new Random(20261129L);
        int[] values = new int[50_000];
        for (int i = 0; i < values.length; i++) {
            values[i] = random.nextInt();
        }
        int[] result = PilotKernels.topK(values, 64);
        long[][] intervals = new long[4_096][2];
        for (int i = 0; i < intervals.length; i++) {
            long start = random.nextInt(100_000);
            intervals[i] = new long[] {start, start + random.nextInt(64)};
        }
        long[][] union = PilotKernels.union(intervals);
        System.out.println("{\"driver\":\"selection-and-coverage-pipeline\",\"topk_first\":"
                + result[0] + ",\"union_count\":" + union.length + "}");
    }

    /** In-place bounded reverse for the permutation probe; preserves multiplicity. */
    private static void reverse(int[] values) {
        for (int i = 0; i < values.length / 2; i++) {
            int j = values.length - 1 - i;
            int tmp = values[i];
            values[i] = values[j];
            values[j] = tmp;
        }
    }

    /** Explicit check independent of the JVM assertion setting. */
    private static void require(boolean property, String message) {
        if (!property) {
            throw new AssertionError(message);
        }
    }
}
