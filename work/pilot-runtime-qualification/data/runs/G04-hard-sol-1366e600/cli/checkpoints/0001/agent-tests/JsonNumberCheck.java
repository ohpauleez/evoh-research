import com.google.gson.Gson;
import com.google.gson.JsonPrimitive;
import com.google.gson.Strictness;
import com.google.gson.internal.LazilyParsedNumber;
import com.google.gson.stream.JsonWriter;
import java.io.StringWriter;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

public final class JsonNumberCheck {
  private static final Gson GSON = new Gson();
  private static int checks;

  private static final class TextNumber extends Number {
    private final String text;

    TextNumber(String text) { this.text = text; }
    @Override public int intValue() { return 1; }
    @Override public long longValue() { return 1; }
    @Override public float floatValue() { return 1; }
    @Override public double doubleValue() { return 1; }
    @Override public String toString() { return text; }
  }

  private static String write(Number number, Strictness strictness) throws Exception {
    StringWriter output = new StringWriter();
    JsonWriter writer = new JsonWriter(output);
    writer.setStrictness(strictness);
    writer.value(number);
    writer.close();
    return output.toString();
  }

  private static void equal(String expected, String actual) {
    checks++;
    if (!expected.equals(actual)) {
      throw new AssertionError("Expected " + expected + ", got " + actual);
    }
  }

  private interface Action { void run() throws Exception; }

  private static void rejects(Action action) throws Exception {
    checks++;
    try {
      action.run();
    } catch (IllegalArgumentException expected) {
      return;
    }
    throw new AssertionError("Malformed numeric string was accepted");
  }

  public static void main(String[] args) throws Exception {
    if (args.length != 0 && args[0].equals("--reproduce")) {
      String malformed = "1.\u0661";
      equal(malformed, write(new TextNumber(malformed), Strictness.STRICT));
      System.out.println("Reproduced: STRICT writer emitted malformed numeric JSON: "
          + malformed + " (fraction digit U+0661)");
      return;
    }

    String[] valid = {
      "0", "-0", "1", "-123", "0.0", "-0.123", "123.4567890", "1e0",
      "1E+10", "1e-10", "-1.0E+999999", "123456789012345678901234567890"
    };
    String[] invalid = {
      "", "-", "+1", "01", "-01", ".1", "1.", "1e", "1e+", "1e-",
      "1.2.3", " 1", "1 ", "0x10", "1_0", "1\n", "\u0661", "1e\u0661",
      "1.\u0661", "-0.\u06f2", "1.\uff13", "1.\u0967e+2", "1.\u066123",
      "1.2\u0661", "1.\ud835\udfcf", "1.\u00b2"
    };
    for (Strictness strictness : Strictness.values()) {
      for (String text : valid) {
        equal(text, write(new TextNumber(text), strictness));
        equal(text, write(new LazilyParsedNumber(text), strictness));
      }
      for (String text : invalid) {
        rejects(() -> write(new TextNumber(text), strictness));
        rejects(() -> write(new LazilyParsedNumber(text), strictness));
      }
      // Check every non-ASCII BMP digit at the affected position, with suffixes.
      for (int c = 128; c <= Character.MAX_VALUE; c++) {
        if (Character.isDigit((char) c)) {
          for (String suffix : new String[] {"", "23", "e+2"}) {
            String text = "1." + (char) c + suffix;
            rejects(() -> write(new TextNumber(text), strictness));
          }
        }
      }
      for (String special : new String[] {"NaN", "Infinity", "-Infinity"}) {
        if (strictness == Strictness.LENIENT) {
          equal(special, write(new TextNumber(special), strictness));
        } else {
          rejects(() -> write(new TextNumber(special), strictness));
        }
      }
      for (Number number : new Number[] {
          (byte) 1, (short) 2, 3, 4L, 1.25f, -2.5d,
          new BigInteger("123456789012345678901234567890"),
          new BigDecimal("1.234567890E+1000"), new AtomicInteger(5), new AtomicLong(6)
      }) {
        equal(number.toString(), write(number, strictness));
      }
      equal("null", write(null, strictness));
    }
    for (String text : invalid) {
      rejects(() -> GSON.toJson(new JsonPrimitive(new TextNumber(text))));
      rejects(() -> GSON.toJson(new JsonPrimitive(new LazilyParsedNumber(text))));
    }
    for (String text : valid) {
      equal(text, GSON.toJson(new JsonPrimitive(new TextNumber(text))));
    }
    System.out.println("Passed " + checks + " numeric serialization checks");
  }
}
