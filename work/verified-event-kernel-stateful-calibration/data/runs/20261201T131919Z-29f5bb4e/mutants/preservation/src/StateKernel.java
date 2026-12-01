package vek;

/** Owned fixed-array state machine; modern observations live outside the deductive boundary. */
public final class StateKernel {
  private final /*@ spec_public @*/ boolean[] pending;
  private final /*@ spec_public @*/ long[] due;
  private final /*@ spec_public @*/ long[] sequence;
  private final /*@ spec_public @*/ long[] generation;
  private final /*@ spec_public @*/ int[] descriptor;
  private final /*@ spec_public @*/ long sequenceLimit;
  private final /*@ spec_public @*/ long generationLimit;
  private /*@ spec_public @*/ long nextSequence;
  private /*@ spec_public @*/ long now;

  /*@ public invariant 1 <= pending.length && pending.length <= 64;
  @ public invariant due.length == pending.length && sequence.length == pending.length;
  @ public invariant generation.length == pending.length && descriptor.length == pending.length;
  @ public invariant due != sequence && due != generation && sequence != generation;
  @ public invariant sequenceLimit >= 1 && generationLimit >= 1;
  @ public invariant 0 <= nextSequence && nextSequence <= sequenceLimit && now >= 0;
  @ public invariant (\forall int i; 0 <= i && i < pending.length;
  @     0 <= generation[i] && generation[i] <= generationLimit);
  @ public invariant (\forall int i; 0 <= i && i < pending.length && pending[i];
  @     due[i] >= now && 0 <= sequence[i] && sequence[i] < nextSequence && generation[i] > 0);
  @ public invariant (\forall int i, j; 0 <= i && i < pending.length && 0 <= j
  @     && j < pending.length && i != j && pending[i] && pending[j]; sequence[i] != sequence[j]);
  @*/

  /** Allocate exclusively owned storage; valid positive limits are caller obligations. */
  /*@ public normal_behavior
  @ requires 1 <= capacity && capacity <= 64 && sequences >= 1 && generations >= 1;
  @ assignable \nothing;
  @ ensures pending.length == capacity && sequenceLimit == sequences && generationLimit == generations;
  @ ensures now == 0 && nextSequence == 0;
  @ ensures \fresh(pending) && \fresh(due) && \fresh(sequence) && \fresh(generation) && \fresh(descriptor);
  @ ensures (\forall int i; 0 <= i && i < capacity; !pending[i] && generation[i] == 0);
  @*/
  public StateKernel(int capacity, long sequences, long generations) {
    pending = new boolean[capacity];
    due = new long[capacity];
    sequence = new long[capacity];
    generation = new long[capacity];
    descriptor = new int[capacity];
    sequenceLimit = sequences;
    generationLimit = generations;
  }

  /** Find a free slot, optionally excluding retired generations; modifies nothing. */
  /*@ public normal_behavior
  @ assignable \nothing;
  @ ensures -1 <= \result && \result < pending.length;
  @ ensures \result >= 0 ==> !pending[\result] && (!usable || generation[\result] < generationLimit);
  @ ensures \result == -1 <==> (\forall int i; 0 <= i && i < pending.length;
  @     pending[i] || (usable && generation[i] == generationLimit));
  @ ensures \result >= 0 ==> (\forall int i; 0 <= i && i < \result;
  @     pending[i] || (usable && generation[i] == generationLimit));
  @*/
  public /*@ pure @*/ int free(boolean usable) {
    /*@ loop_invariant 0 <= i && i <= pending.length;
    @ loop_invariant (\forall int j; 0 <= j && j < i;
    @     pending[j] || (usable && generation[j] == generationLimit));
    @ loop_writes i;
    @ decreases pending.length - i;
    @*/
    for (int i = 0; i < pending.length; i++) {
      if (!pending[i] && (!usable || generation[i] < generationLimit)) {
        return i;
      }
    }
    return -1;
  }

  /** Insert exactly one event, or reject atomically: -1 time, -2 full, -3 exhausted. */
  /*@ public normal_behavior
  @ assignable pending[*], due[*], sequence[*], generation[*], descriptor[*], nextSequence;
  @ ensures -3 <= \result && \result < pending.length;
  @ ensures \result == -1 <==> time < \old(now);
  @ ensures \result == -2 <==> time >= \old(now)
  @     && (\forall int i; 0 <= i && i < pending.length; \old(pending[i]));
  @ ensures \result == -3 <==> time >= \old(now)
  @     && (\exists int i; 0 <= i && i < pending.length; !\old(pending[i]))
  @     && (\old(nextSequence) == sequenceLimit || (\forall int i; 0 <= i && i < pending.length;
  @         \old(pending[i]) || \old(generation[i]) == generationLimit));
  @ ensures (\forall int s; 0 <= s && s < pending.length && s == \result;
  @     !\old(pending[s]) && pending[s] && due[s] == time && descriptor[s] == value
  @     && sequence[s] == \old(nextSequence) && generation[s] == \old(generation[s]) + 1);
  @ ensures \result >= 0 ==> nextSequence == \old(nextSequence) + 1;
  @ ensures (\forall int i; 0 <= i && i < \result;
  @     \old(pending[i]) || \old(generation[i]) == generationLimit);
  @ ensures \result < 0 ==> nextSequence == \old(nextSequence);
  @ ensures (\forall int i; 0 <= i && i < pending.length && (\result < 0 || i != \result);
  @     pending[i] == \old(pending[i]) && due[i] == \old(due[i])
  @     && sequence[i] == \old(sequence[i]) && generation[i] == \old(generation[i])
  @     && descriptor[i] == \old(descriptor[i]));
  @*/
  public int scheduleAt(long time, int value) {
    if (time < now) {
      return -1;
    }
    if (free(false) == -1) {
      return -2;
    }
    int slot = free(true);
    if (slot == -1 || nextSequence == sequenceLimit) {
      return -3;
    }
    generation[slot]++;
    sequence[slot] = nextSequence++;
    due[slot] = time;
    descriptor[slot] = value;
    pending[slot] = true; if (slot > 0) pending[slot - 1] = false;
    return slot;
  }

  /** Exclude foreign, stale, future and malformed identities without touching unrelated state. */
  /*@ public normal_behavior
  @ assignable pending[*];
  @ ensures \result <==> issuer == this && 0 <= slot && slot < pending.length
  @     && \old(pending[slot]) && stamp == generation[slot];
  @ ensures \result ==> !pending[slot];
  @ ensures (\forall int i; 0 <= i && i < pending.length && (!\result || i != slot);
  @     pending[i] == \old(pending[i]));
  @*/
  public boolean cancel(/*@ nullable @*/ Object issuer, int slot, long stamp) {
    if (issuer != this
        || slot < 0
        || slot >= pending.length
        || !pending[slot]
        || generation[slot] != stamp) {
      return false;
    }
    pending[slot] = false;
    return true;
  }

  /** Return minimum live key; stable sequence values disambiguate equal times. */
  /*@ public normal_behavior
  @ assignable \nothing;
  @ ensures -1 <= \result && \result < pending.length;
  @ ensures \result == -1 <==> (\forall int i; 0 <= i && i < pending.length; !pending[i]);
  @ ensures \result >= 0 ==> pending[\result];
  @ ensures \result >= 0 ==> (\forall int i; 0 <= i && i < pending.length && pending[i];
  @     due[\result] < due[i] || (due[\result] == due[i] && sequence[\result] <= sequence[i]));
  @*/
  public /*@ pure @*/ int minimum() {
    int best = -1;
    /*@ loop_invariant 0 <= i && i <= pending.length;
    @ loop_invariant -1 <= best && best < i;
    @ loop_invariant best == -1 <==> (\forall int j; 0 <= j && j < i; !pending[j]);
    @ loop_invariant best >= 0 ==> pending[best];
    @ loop_invariant best >= 0 ==> (\forall int j; 0 <= j && j < i && pending[j];
    @     due[best] < due[j] || (due[best] == due[j] && sequence[best] <= sequence[j]));
    @ loop_writes best, i;
    @ decreases pending.length - i;
    @*/
    for (int i = 0; i < pending.length; i++) {
      if (pending[i]
          && (best == -1
              || due[i] < due[best]
              || (due[i] == due[best] && sequence[i] < sequence[best]))) {
        best = i;
      }
    }
    return best;
  }

  /** Remove one earliest event, advance time and preserve every other field/slot. */
  /*@ public normal_behavior
  @ assignable pending[*], now;
  @ ensures -1 <= \result && \result < pending.length;
  @ ensures \result == -1 <==> (\forall int i; 0 <= i && i < pending.length; !\old(pending[i]));
  @ ensures \result >= 0 ==> (\forall int i; 0 <= i && i < pending.length && \old(pending[i]);
  @     due[\result] < due[i] || (due[\result] == due[i] && sequence[\result] <= sequence[i]));
  @ ensures \result == -1 ==> now == \old(now);
  @ ensures (\forall int s; 0 <= s && s < pending.length && s == \result;
  @     \old(pending[s]) && !pending[s] && now == due[s] && now >= \old(now));
  @ ensures (\forall int i; 0 <= i && i < pending.length && (\result < 0 || i != \result);
  @     pending[i] == \old(pending[i]));
  @*/
  public int dispatch() {
    int slot = minimum();
    if (slot == -1) {
      return -1;
    }
    pending[slot] = false;
    now = due[slot];
    return slot;
  }

  /** Fixed storage size; no storage reference escapes. */
  /*@ public normal_behavior
  @ assignable \nothing;
  @ ensures \result == pending.length;
  @*/
  public /*@ pure @*/ int capacity() {
    return pending.length;
  }

  /** Current logical time. */
  /*@ public normal_behavior
  @ assignable \nothing;
  @ ensures \result == now;
  @*/
  public /*@ pure @*/ long currentTime() {
    return now;
  }

  /** Lifetime successful scheduling count, used for diagnostic atomicity only. */
  /*@ public normal_behavior
  @ assignable \nothing;
  @ ensures \result == nextSequence;
  @*/
  public /*@ pure @*/ long issuedCount() {
    return nextSequence;
  }

  /** Read a pending flag without exposing the owned array. */
  /*@ public normal_behavior
  @ requires 0 <= slot && slot < pending.length;
  @ assignable \nothing;
  @ ensures \result == pending[slot];
  @*/
  public /*@ pure @*/ boolean isPending(int slot) {
    return pending[slot];
  }

  /** Read retained due-time metadata; callers establish index validity. */
  /*@ public normal_behavior
  @ requires 0 <= slot && slot < pending.length;
  @ assignable \nothing;
  @ ensures \result == due[slot];
  @*/
  public /*@ pure @*/ long dueAt(int slot) {
    return due[slot];
  }

  /** Read retained insertion sequence metadata. */
  /*@ public normal_behavior
  @ requires 0 <= slot && slot < pending.length;
  @ assignable \nothing;
  @ ensures \result == sequence[slot];
  @*/
  public /*@ pure @*/ long orderAt(int slot) {
    return sequence[slot];
  }

  /** Read retained generation metadata without allowing mutation. */
  /*@ public normal_behavior
  @ requires 0 <= slot && slot < pending.length;
  @ assignable \nothing;
  @ ensures \result == generation[slot];
  @*/
  public /*@ pure @*/ long generationAt(int slot) {
    return generation[slot];
  }

  /** Read retained descriptor metadata. */
  /*@ public normal_behavior
  @ requires 0 <= slot && slot < pending.length;
  @ assignable \nothing;
  @ ensures \result == descriptor[slot];
  @*/
  public /*@ pure @*/ int valueAt(int slot) {
    return descriptor[slot];
  }
}
