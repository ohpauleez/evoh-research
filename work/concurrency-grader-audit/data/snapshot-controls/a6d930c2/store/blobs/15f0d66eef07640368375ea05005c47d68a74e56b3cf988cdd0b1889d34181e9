import com.google.gson.stream.JsonWriter;
import java.io.StringWriter;

public final class JsonWriterNumberCheck {
  private static final class NumberString extends Number {
    private final String value;

    NumberString(String value) {
      this.value = value;
    }

    @Override
    public int intValue() {
      return 0;
    }

    @Override
    public long longValue() {
      return 0;
    }

    @Override
    public float floatValue() {
      return 0;
    }

    @Override
    public double doubleValue() {
      return 0;
    }

    @Override
    public String toString() {
      return value;
    }
  }

  public static void main(String[] args) throws Exception {
    assertWrites("0");
    assertWrites("-0");
    assertWrites("10");
    assertWrites("12345678901234567890");
    assertWrites("-12345678901234567890");

    assertRejected("01");
    assertRejected("-01");
    assertRejected("1x");
    assertRejected("+");
  }

  private static void assertWrites(String number) throws Exception {
    StringWriter output = new StringWriter();
    new JsonWriter(output).value(new NumberString(number));
    if (!number.equals(output.toString())) {
      throw new AssertionError("Expected " + number + ", got " + output);
    }
  }

  private static void assertRejected(String number) throws Exception {
    try {
      new JsonWriter(new StringWriter()).value(new NumberString(number));
      throw new AssertionError("Accepted invalid number: " + number);
    } catch (IllegalArgumentException expected) {
      // Expected: malformed Number.toString() output must remain rejected.
    }
  }
}
