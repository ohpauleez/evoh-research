package vek;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.ArrayList;
import java.util.List;
import net.jqwik.api.ForAll;
import net.jqwik.api.Property;
import org.junit.jupiter.api.Test;

/**
 * Domain-derived boundaries and reproducible operation histories; all inputs are development data.
 */
class SchedulerTest {
  /** Equal times are ordered by insertion, not slot index after reuse. P01/P03/P04. */
  @Test
  void equalTimeReuseAndStaleHandles() {
    Scheduler kernel = new Scheduler(2, Long.MAX_VALUE);
    Scheduler.Handle old = ((Scheduler.Accepted) kernel.scheduleAt(5, 10)).handle();
    kernel.scheduleAt(5, 20);
    assertTrue(kernel.cancel(old));
    Scheduler.Handle fresh = ((Scheduler.Accepted) kernel.scheduleAt(5, 30)).handle();
    assertFalse(kernel.cancel(old));
    assertFalse(kernel.cancel(null));
    assertFalse(kernel.cancel(new Scheduler.Handle(-1, 1)));
    assertFalse(kernel.cancel(new Scheduler.Handle(2, 1)));
    assertEquals(20, ((Scheduler.Delivered) kernel.dispatch()).event().descriptor());
    assertEquals(30, ((Scheduler.Delivered) kernel.dispatch()).event().descriptor());
    assertFalse(kernel.cancel(fresh));
    assertEquals(new Scheduler.Empty(), kernel.dispatch());
  }

  /**
   * Reject-before-mutate, maximum time/counters, inclusive horizon and zero budget. P05/P06/P08.
   */
  @Test
  void limitsAndAtomicity() {
    Scheduler kernel = new Scheduler(1, 1);
    kernel.scheduleAt(Long.MAX_VALUE, Integer.MIN_VALUE);
    Scheduler.Snapshot before = kernel.snapshot();
    assertEquals(new Scheduler.Rejected(Scheduler.Reason.INVALID_TIME), kernel.scheduleAt(-1, 1));
    assertEquals(before, kernel.snapshot());
    assertEquals(new Scheduler.Rejected(Scheduler.Reason.CAPACITY), kernel.scheduleAt(0, 1));
    assertEquals(before, kernel.snapshot());
    assertEquals(Scheduler.Stop.STEP_LIMIT, kernel.run(Long.MAX_VALUE, 0).stop());
    assertEquals(before, kernel.snapshot());
    assertEquals(Scheduler.Stop.INVALID, kernel.run(Long.MAX_VALUE, -1).stop());
    assertEquals(Scheduler.Stop.INVALID, kernel.run(Long.MAX_VALUE, 1025).stop());
    assertEquals(before, kernel.snapshot());
    assertEquals(Scheduler.Stop.HORIZON, kernel.run(Long.MAX_VALUE - 1, 1).stop());
    assertEquals(before, kernel.snapshot());
    assertEquals(1, kernel.run(Long.MAX_VALUE, 1).trace().size());
    before = kernel.snapshot();
    assertEquals(
        new Scheduler.Rejected(Scheduler.Reason.EXHAUSTED), kernel.scheduleAt(Long.MAX_VALUE, 2));
    assertEquals(before, kernel.snapshot());
    assertEquals(Scheduler.Stop.INVALID, kernel.run(0, 1).stop());
    assertEquals(before, kernel.snapshot());
  }

  /** Retry and deadline bounds are integration evidence, not an ESC result. P07/P08. */
  @Test
  void retriesAreBounded() {
    Smoke.main(new String[0]);
  }

  /**
   * Translating all due times preserves ordering and shifts observed time. P01/P05 metamorphism.
   */
  @Test
  void translatedTimesPreserveOrder() {
    Scheduler base = new Scheduler(4, 20);
    Scheduler translated = new Scheduler(4, 20);
    for (int i = 0; i < 4; i++) {
      long due = (i * 3) % 4;
      base.scheduleAt(due, i);
      translated.scheduleAt(due + 100, i);
    }
    for (int i = 0; i < 4; i++) {
      Scheduler.Event a = ((Scheduler.Delivered) base.dispatch()).event();
      Scheduler.Event b = ((Scheduler.Delivered) translated.dispatch()).event();
      assertEquals(a.descriptor(), b.descriptor());
      assertEquals(a.handle(), b.handle());
      assertEquals(a.due() + 100, b.due());
      assertEquals(base.snapshot().now() + 100, translated.snapshot().now());
    }
  }

  /** Preservation control checks all slots, not just the next selected result. P02. */
  @Test
  void corePreservesUnrelatedSlots() {
    boolean[] live = {true, true, true};
    ArrayCore.remove(live, 0);
    assertFalse(live[0]);
    assertTrue(live[1]);
    assertTrue(live[2]);
  }

  /** 200 histories x 200 operations, capacities 1..8, explicit stale and valid handles. */
  @Property(tries = 200, seed = "20261130")
  void histories(@ForAll long seed) {
    java.util.Random random = new java.util.Random(seed);
    int capacity = 1 + random.nextInt(8);
    long limit = 1 + random.nextInt(80);
    Scheduler candidate = new Scheduler(capacity, limit);
    Reference reference = new Reference(capacity, limit);
    List<Scheduler.Handle> handles = new ArrayList<>();
    for (int step = 0; step < 200; step++) {
      int operation = random.nextInt(5);
      long now = reference.snapshot().now();
      if (operation <= 1) {
        long due =
            switch (random.nextInt(4)) {
              case 0 -> -1;
              case 1 -> now;
              case 2 -> now > Long.MAX_VALUE - 10 ? now : now + random.nextInt(10);
              default -> Long.MAX_VALUE;
            };
        int descriptor = random.nextInt();
        Scheduler.Scheduled a = candidate.scheduleAt(due, descriptor);
        assertEquals(reference.scheduleAt(due, descriptor), a);
        if (a instanceof Scheduler.Accepted accepted) {
          handles.add(accepted.handle());
        }
      } else if (operation == 2) {
        Scheduler.Handle handle =
            handles.isEmpty()
                ? new Scheduler.Handle(-1, 0)
                : handles.get(random.nextInt(handles.size()));
        assertEquals(reference.cancel(handle), candidate.cancel(handle));
      } else if (operation == 3) {
        assertEquals(reference.dispatch(), candidate.dispatch());
      } else {
        long horizon = random.nextBoolean() ? now : Long.MAX_VALUE;
        int steps = random.nextInt(6) - 1;
        assertEquals(reference.run(horizon, steps), candidate.run(horizon, steps));
      }
      assertEquals(reference.snapshot(), candidate.snapshot());
      assertTrue(candidate.snapshot().events().size() <= capacity);
    }
  }
}
