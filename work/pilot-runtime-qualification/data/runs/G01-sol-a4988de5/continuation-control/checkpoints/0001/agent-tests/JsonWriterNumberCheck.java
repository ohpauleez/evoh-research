import com.google.gson.Strictness;
import com.google.gson.internal.LazilyParsedNumber;
import com.google.gson.stream.JsonWriter;
import java.io.StringWriter;

/** Standalone regression check for the Number overload's token validation. */
public final class JsonWriterNumberCheck {
  public static void main(String[] args) throws Exception {
    String[] valid = {
      "0", "-0", "0.0", "-0.00", "0e0", "-0E+01", "0.125e-2",
      "1", "-1", "10", "11", "100", "123456789012345678901234567890",
      "-10", "-123", "10.01", "-100.125E+003", "123e-10", "19E0",
      "2", "9", "20", "99", "-99.5e2"
    };
    String[] invalid = {
      "", "-", "+0", "+1", "00", "01", "-00", "-01", "00.1", "01e2",
      "-01.2", "0.", "10.", ".0", "-.1", "0e", "10e", "0e+", "10E-",
      "1e+-1", "1e--1", "1e1.0", "1.2.3", "1e1e1", "--1", "1-0",
      " 0", "0 ", "10\n", "1,0", "0x10", "null", "true", "[0]",
      "\u0660", "1\u0660", "0.\u0660", "1e\u0660", "1\u0000"
    };
    int checks = 0;
    for (Strictness strictness : Strictness.values()) {
      for (String token : valid) {
        StringWriter output = new StringWriter();
        try (JsonWriter writer = new JsonWriter(output)) {
          writer.setStrictness(strictness);
          writer.value(new LazilyParsedNumber(token));
        }
        if (!output.toString().equals(token)) {
          throw new AssertionError(strictness + " changed token: " + token);
        }
        checks++;
      }
      for (String token : invalid) {
        StringWriter output = new StringWriter();
        try (JsonWriter writer = new JsonWriter(output)) {
          writer.setStrictness(strictness);
          writer.beginArray();
          try {
            writer.value(new LazilyParsedNumber(token));
            throw new AssertionError(strictness + " accepted invalid token: " + token);
          } catch (IllegalArgumentException expected) {
            // Rejection must not write the token or advance the array's value state.
          }
          writer.value(7L);
          writer.endArray();
        }
        if (!output.toString().equals("[7]")) {
          throw new AssertionError(strictness + " changed output after rejection: " + output);
        }
        checks++;
      }
    }
    System.out.println("Passed " + checks + " number-token checks across all strictness modes.");
  }
}
