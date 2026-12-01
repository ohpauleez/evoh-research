package vek;

import static org.junit.jupiter.api.Assertions.*;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/**
 * Same suite runs unchanged for baseline and every candidate mutant; all cases are development
 * data.
 */
class SchedulerTest {
  private static final Map<String, Long> COVERAGE = new TreeMap<>();

  /** Count actual semantic outcomes, not statements or annotation counts. */
  static void count(String key) {
    COVERAGE.merge(key, 1L, Long::sum);
  }

  /** Export cumulative coverage for both JUnit examples and each completed jqwik history. */
  @AfterEach
  void saveCoverage() throws Exception {
    persistCoverage();
  }

  /** Shared report writer; does not encode either implementation's behavior. */
  static void persistCoverage() throws Exception {
    Path file = Path.of(System.getProperty("coverage.file"));
    Files.createDirectories(file.getParent());
    List<String> rows =
        COVERAGE.entrySet().stream().map(e -> "\"" + e.getKey() + "\":" + e.getValue()).toList();
    Files.writeString(file, "{" + String.join(",", rows) + "}\n");
  }

  /**
   * Behavioral observations use logical command identities rather than either implementation's
   * layout.
   */
  record Observed(int id, long due, long order, int value) {}

  /** Independent handle maps: only relations to accepted scheduling commands are compared. */
  static final class Pair {
    final Scheduler candidate;
    final Reference model;
    final List<Scheduler.Handle> handles = new ArrayList<>();
    final List<Reference.Ticket> tickets = new ArrayList<>();
    final Map<Scheduler.Handle, Integer> ids = new HashMap<>();
    final Map<Reference.Ticket, Integer> modelIds = new HashMap<>();
    final String stream;

    Pair(int capacity, long sequences, long generations) {
      this(capacity, sequences, generations, "example");
    }

    Pair(int capacity, long sequences, long generations, String stream) {
      candidate = new Scheduler(capacity, sequences, generations);
      model = new Reference(capacity, sequences, generations);
      this.stream = stream;
      count(stream + ".capacity." + capacity);
    }

    void schedule(long due, int value) {
      Scheduler.Diagnostic before = candidate.diagnostic();
      Scheduler.Scheduled a = candidate.scheduleAt(due, value);
      Reference.Scheduled b = model.schedule(due, value);
      Scheduler.Status status =
          a instanceof Scheduler.Accepted
              ? Scheduler.Status.ACCEPTED
              : ((Scheduler.Rejected) a).reason();
      assertEquals(b.status(), status);
      count(stream + ".schedule." + status);
      if (a instanceof Scheduler.Accepted accepted) {
        int id = handles.size();
        handles.add(accepted.handle());
        tickets.add(b.ticket());
        ids.put(accepted.handle(), id);
        modelIds.put(b.ticket(), id);
        assertNotNull(accepted.handle());
      } else {
        assertEquals(before, candidate.diagnostic(), "rejection atomicity");
      }
      compare();
    }

    void cancel(int index) {
      Scheduler.Diagnostic before = candidate.diagnostic();
      boolean result = candidate.cancel(handles.get(index));
      assertEquals(model.cancel(tickets.get(index)), result);
      count(stream + ".cancel." + result);
      if (!result) {
        assertEquals(before, candidate.diagnostic());
      }
      compare();
    }

    Observed observe(Scheduler.Event e) {
      Integer id = ids.get(e.handle());
      assertNotNull(id, "candidate returned unknown event identity");
      return new Observed(id, e.due(), e.order(), e.descriptor());
    }

    Observed observe(Reference.Entry e) {
      Integer id = modelIds.get(e.ticket());
      assertNotNull(id, "reference returned unknown event identity");
      return new Observed(id, e.due(), e.order(), e.value());
    }

    void dispatch() {
      Scheduler.Dispatch a = candidate.dispatch();
      Reference.Entry b = model.dispatch();
      assertEquals(b == null, a instanceof Scheduler.Empty);
      if (a instanceof Scheduler.Delivered delivered) {
        assertEquals(observe(b), observe(delivered.event()));
      }
      count(stream + (a instanceof Scheduler.Empty ? ".dispatch.empty" : ".dispatch.delivered"));
      compare();
    }

    void run(long horizon, int steps) {
      Scheduler.Diagnostic before = candidate.diagnostic();
      Scheduler.Run a = candidate.run(horizon, steps);
      Reference.Run b = model.run(horizon, steps);
      assertEquals(b.stop(), a.stop());
      assertEquals(
          b.trace().stream().map(this::observe).toList(),
          a.trace().stream().map(this::observe).toList());
      count(stream + ".run." + a.stop());
      if (a.stop() == Scheduler.Stop.INVALID || steps == 0) {
        assertEquals(before, candidate.diagnostic());
      }
      compare();
    }

    void compare() {
      assertEquals(model.now(), candidate.now());
      assertEquals(
          model.events().stream().map(this::observe).toList(),
          candidate.events().stream().map(this::observe).toList());
    }
  }

  /** Retirement is independently reachable while sequence budget remains. */
  @Test
  void retiredSlotDoesNotExhaustOtherSlots() {
    Pair p = new Pair(2, 20, 1);
    p.schedule(1, 10);
    p.cancel(0);
    p.schedule(1, 20);
    assertEquals(1, p.candidate.events().size());
    count("scenario.retirement.reuse-other");
    p.cancel(1);
    p.schedule(1, 30);
    assertEquals(0, p.candidate.events().size());
  }

  /** Local stale handle rejection must survive reuse; time ties remain insertion ordered. */
  @Test
  void staleAndEqualTimeOrdering() {
    Pair p = new Pair(2, 100, 100);
    p.schedule(5, 1);
    p.schedule(5, 2);
    p.cancel(0);
    p.schedule(5, 3);
    p.cancel(0);
    count("scenario.reuse.stale");
    count("scenario.ordering.equal-time");
    p.dispatch();
    p.dispatch();
    p.dispatch();
  }

  /** Foreign handles matching slot/generation cannot cancel events in another instance. */
  @Test
  void ownerFutureAndMalformedHandles() throws Exception {
    Scheduler a = new Scheduler(1, 100, 100);
    Scheduler b = new Scheduler(1, 100, 100);
    Scheduler.Handle handle = ((Scheduler.Accepted) a.scheduleAt(0, 7)).handle();
    b.scheduleAt(0, 8);
    Scheduler.Diagnostic before = b.diagnostic();
    assertFalse(b.cancel(handle));
    assertEquals(before, b.diagnostic());
    count("scenario.handle.foreign");
    assertEquals(0, Scheduler.Handle.class.getConstructors().length);
    assertFalse(a.cancel(null));
    for (int slot : new int[] {-1, 0, 64}) {
      Scheduler.Handle future = forge(handle, slot, 2);
      before = a.diagnostic();
      assertFalse(a.cancel(future));
      assertEquals(before, a.diagnostic());
      count("scenario.handle.future-or-malformed");
    }
  }

  /** Reflection is test-only invalid-input injection, outside the supported opaque-handle API. */
  private static Scheduler.Handle forge(Scheduler.Handle sample, int slot, long stamp)
      throws Exception {
    Field owner = Scheduler.Handle.class.getDeclaredField("owner");
    owner.setAccessible(true);
    Constructor<Scheduler.Handle> ctor =
        Scheduler.Handle.class.getDeclaredConstructor(StateKernel.class, int.class, long.class);
    ctor.setAccessible(true);
    return ctor.newInstance(owner.get(sample), slot, stamp);
  }

  /** Atomicity covers counters and dead slots as well as visible pending state. */
  @Test
  void rejectionAndExhaustion() {
    Pair p = new Pair(1, 1, 100);
    p.schedule(0, 1);
    p.schedule(-1, 2);
    p.schedule(0, 3);
    p.dispatch();
    p.schedule(0, 4);
    Pair full = new Pair(2, Long.MAX_VALUE, Long.MAX_VALUE);
    full.schedule(Long.MAX_VALUE, 1);
    full.schedule(Long.MAX_VALUE, 2);
    full.run(Long.MAX_VALUE - 1, 1);
    full.run(Long.MAX_VALUE, 1);
    full.schedule(0, 3);
    full.run(0, 1);
  }

  /** Independent examples pin every stop precedence and inclusive boundary. */
  @Test
  void runnerBoundaries() {
    Pair p = new Pair(3, 100, 100);
    p.run(0, 0);
    p.run(0, 1);
    p.run(-1, 1);
    p.run(0, -1);
    p.run(0, 1025);
    p.schedule(1, 1);
    p.schedule(1, 2);
    p.schedule(2, 3);
    p.run(0, 3);
    p.run(1, 0);
    p.run(1, 1);
    p.run(1, 1);
    p.run(2, 1);
  }

  /** Public outcomes exclude contradictory status/handle values and empty null sentinels. */
  @Test
  void explicitOutcomesAndIdentityDiagnostics() {
    Scheduler s = new Scheduler(1, 10, 10);
    assertSame(Scheduler.Empty.INSTANCE, s.dispatch());
    assertInstanceOf(Scheduler.Rejected.class, s.scheduleAt(-1, 3));
    assertThrows(NullPointerException.class, () -> new Scheduler.Accepted(null));
    assertThrows(
        IllegalArgumentException.class, () -> new Scheduler.Rejected(Scheduler.Status.ACCEPTED));
    Pair p = new Pair(1, 10, 10);
    Scheduler.Handle foreign = ((Scheduler.Accepted) s.scheduleAt(0, 1)).handle();
    AssertionError failure =
        assertThrows(AssertionError.class, () -> p.observe(new Scheduler.Event(foreign, 0, 0, 1)));
    assertTrue(failure.getMessage().contains("candidate returned unknown event identity"));
  }

  /** Resource wear can affect rejection; index renaming alone must not be mistaken for a bug. */
  @Test
  void resourceWearInteraction() {
    Pair p = new Pair(2, 100, 2);
    p.schedule(0, 1);
    p.cancel(0);
    p.schedule(0, 2);
    p.schedule(0, 3);
    p.cancel(1);
    p.schedule(0, 4); // One live event; other resource is retired.
    assertEquals(1, p.candidate.events().size());
    count("scenario.retirement.pending-interaction");
  }

  /** No collaborator can access mutable representation through ordinary Java field access. */
  @Test
  void kernelRepresentationIsPrivate() {
    for (Field field : StateKernel.class.getDeclaredFields()) {
      if (!field.isSynthetic()) {
        assertTrue(java.lang.reflect.Modifier.isPrivate(field.getModifiers()), field.getName());
      }
    }
    for (java.lang.reflect.Method method : StateKernel.class.getDeclaredMethods()) {
      assertFalse(method.getReturnType().isArray(), method.getName());
    }
  }
}
