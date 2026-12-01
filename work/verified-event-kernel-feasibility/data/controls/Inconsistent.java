package vek;

/** Deliberately vacuous specification; feasibility checking must reject it. */
public final class Inconsistent {
  /** Utility class. */
  private Inconsistent() {}

  /*@ public normal_behavior
  @ requires value > 0 && value < 0;
  @ assignable \nothing;
  @ ensures \result == value;
  @*/
  public static int impossible(int value) {
    return value;
  }
}
