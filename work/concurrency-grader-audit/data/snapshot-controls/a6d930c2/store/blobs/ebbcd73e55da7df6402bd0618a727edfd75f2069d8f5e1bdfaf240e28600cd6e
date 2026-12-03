import com.google.gson.stream.JsonWriter;
import java.io.StringWriter;

public final class JsonWriterRejectsNonAsciiFractionDigit {
  private static final class MalformedNumber extends Number {
    @Override
    public int intValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public long longValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public float floatValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public double doubleValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public String toString() {
      return "1.\u0661";
    }
  }

  public static void main(String[] args) throws Exception {
    JsonWriter writer = new JsonWriter(new StringWriter());
    try {
      writer.value(new MalformedNumber());
      throw new AssertionError("Expected malformed JSON number to be rejected");
    } catch (IllegalArgumentException expected) {
      // Expected: JSON number syntax permits only ASCII digits.
    }
  }
}
