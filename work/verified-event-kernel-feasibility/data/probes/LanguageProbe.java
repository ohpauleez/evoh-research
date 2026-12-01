package vek;

/** Probe only: modern API features are not required inside the array proof boundary. */
public final class LanguageProbe {
    /** A sealed domain with one record outcome. */
    public sealed interface Outcome permits Value {}
    /** Modern record carrier. */
    public record Value(int value) implements Outcome {}

    /** Utility class. */
    private LanguageProbe() {}

    /*@ public normal_behavior
      @ assignable \nothing;
      @ ensures \result == input;
      @*/
    public static int identity(int input) {
        Value result = new Value(input);
        return result.value();
    }
}
