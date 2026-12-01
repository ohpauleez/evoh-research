package vek;

import java.util.List;
import net.jqwik.api.Arbitraries;
import net.jqwik.api.Arbitrary;
import net.jqwik.api.ForAll;
import net.jqwik.api.Property;
import net.jqwik.api.Provide;

/** Separate engine report identity prevents Surefire XML overwriting JUnit examples. */
class HistoryTest {
  /** Structured lists shrink as operations instead of opaque seeds. */
  @Provide
  Arbitrary<List<Integer>> operations() {
    return Arbitraries.integers().between(0, 11).list().ofMinSize(20).ofMaxSize(160);
  }

  /** Capacities and small independent budgets are generated, not fixed examples. */
  @Provide
  Arbitrary<Integer> capacities() {
    return Arbitraries.integers().between(1, 8);
  }

  @Provide
  Arbitrary<Integer> limits() {
    return Arbitraries.integers().between(1, 12);
  }

  /**
   * Ordinary live histories use no terminal time/issuance boundary; examples test those separately.
   */
  @Property(tries = 200, seed = "20261201")
  void activeHistories(
      @ForAll("operations") List<Integer> operations, @ForAll("capacities") int capacity)
      throws Exception {
    exercise(
        new SchedulerTest.Pair(capacity, Long.MAX_VALUE, Long.MAX_VALUE, "active"),
        operations,
        "active");
  }

  /** Lifecycle/exhaustion coverage complements, rather than replaces, live ordinary work. */
  @Property(tries = 200, seed = "20261202")
  void lifecycleHistories(
      @ForAll("operations") List<Integer> operations,
      @ForAll("capacities") int capacity,
      @ForAll("limits") int sequences,
      @ForAll("limits") int generations)
      throws Exception {
    exercise(
        new SchedulerTest.Pair(capacity, sequences, generations, "lifecycle"),
        operations,
        "lifecycle");
  }

  private void exercise(SchedulerTest.Pair p, List<Integer> operations, String stream)
      throws Exception {
    for (int step = 0; step < operations.size(); step++) {
      int operation = operations.get(step);
      long now = p.model.now();
      switch (operation) {
        case 0, 1, 2, 3 -> p.schedule(now + operation % 3, step);
        case 4 -> p.schedule(-1, step);
        case 5, 6 -> p.dispatch();
        case 7, 8 -> {
          if (!p.handles.isEmpty()) {
            p.cancel(step % p.handles.size());
          }
        }
        case 9 -> p.run(now, 0);
        case 10 -> p.run(now + 1, 2);
        default -> p.run(now + 2, 1);
      }
      SchedulerTest.count(stream + ".history.operations");
    }
    SchedulerTest.count(stream + ".history.completed");
    SchedulerTest.persistCoverage();
  }
}
