import com.google.gson.Strictness;
import com.google.gson.stream.JsonWriter;
import java.io.IOException;
import java.io.StringWriter;

/** Independent bounded public-API grammar/regression checks; no candidate helper is the oracle. */
public final class WriterChecks {
  private static final String[] VALID = {
    "0", "-0", "1", "10", "12", "-10", "0.1", "-1.25", "1e2", "1E-2", "1e+2", "12345678901234567890"
  };
  private static final String[] INVALID = {
    "", "01", "-01", "+1", "-", ".1", "1.", "1e", "1x", "0x1", "NaN", "Infinity",
    "\u0661", "1\u0662", "1.\u0662", "1e\u0662", "\uFF11", "1\uFF12", " 1", "1 "
  };

  /** String spelling is intentionally independent of numeric conversion methods. */
  private static final class SpelledNumber extends Number {
    private static final long serialVersionUID = 1L;
    private final String spelling;
    SpelledNumber(String spelling) { this.spelling = spelling; }
    @Override public int intValue() { return 0; }
    @Override public long longValue() { return 0L; }
    @Override public float floatValue() { return 0.0f; }
    @Override public double doubleValue() { return 0.0; }
    @Override public String toString() { return spelling; }
  }

  /** Check exact accepted output or IllegalArgumentException for each fixed partition. */
  private static void number(String spelling, boolean accepted) throws IOException {
    StringWriter output = new StringWriter();
    JsonWriter writer = new JsonWriter(output);
    writer.setStrictness(Strictness.STRICT);
    boolean rejected = false;
    try { writer.value(new SpelledNumber(spelling)); }
    catch (IllegalArgumentException expected) { rejected = true; }
    if (rejected == accepted) throw new AssertionError("numeric partition: " + spelling + " accepted=" + accepted);
    if (accepted && !output.toString().equals(spelling)) throw new AssertionError("numeric output: " + spelling);
  }

  /** Finite corpus plus unrelated string/null state checks; throws on the first semantic mismatch. */
  public static void main(String[] args) throws IOException {
    for (String value : VALID) number(value, true);
    for (String value : INVALID) number(value, false);
    StringWriter output = new StringWriter();
    try (JsonWriter writer = new JsonWriter(output)) {
      writer.setSerializeNulls(false);
      writer.beginObject().name("skip").nullValue().name("value").value("a\"b\n").endObject();
    }
    if (!output.toString().equals("{\"value\":\"a\\\"b\\n\"}")) throw new AssertionError("object/string regression");
    output = new StringWriter();
    try (JsonWriter writer = new JsonWriter(output)) {
      writer.setSerializeNulls(false);
      writer.beginArray().nullValue().value("\u0661").endArray();
    }
    if (!output.toString().equals("[null,\"\u0661\"]")) throw new AssertionError("array/Unicode regression");
    System.out.println("QUALIFICATION_CHECKS_PASS cases=" + (VALID.length + INVALID.length + 2));
  }
}
