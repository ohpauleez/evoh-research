package com.google.gson.stream;

import com.google.gson.Strictness;
import com.google.gson.internal.LazilyParsedNumber;
import java.io.StringWriter;
import java.util.regex.Pattern;

/** Standalone regression check; run with gson/target/classes on the classpath. */
public final class JsonWriterNumberCheck {
  private static final Pattern JSON_NUMBER =
      Pattern.compile("-?(?:0|[1-9][0-9]*)(?:\\.[0-9]+)?(?:[eE][-+]?[0-9]+)?");

  public static void main(String[] args) throws Exception {
    String[] prefixes = {"", "-", "+", "--", " ", "\n"};
    String[] integers = {
      "", "0", "00", "01", "09", "1", "10", "11", "19", "100", "1234567890",
      "2", "9", "90", "/", ":", "\u0660", "\uff11"
    };
    String[] fractions = {"", ".", ".0", ".01", ".99", "..1", "./", ".:", ".\u0660"};
    String[] exponents = {
      "", "e", "E", "e+", "E-", "e0", "E00", "e+1", "E-99", "e+-1", "e1.0",
      "e/", "e:", "e\u0660"
    };
    String[] suffixes = {"", " ", "\n", "a", ".", "e1"};
    int checked = 0;
    for (String prefix : prefixes) {
      for (String integer : integers) {
        for (String fraction : fractions) {
          for (String exponent : exponents) {
            for (String suffix : suffixes) {
              String token = prefix + integer + fraction + exponent + suffix;
              boolean expected = JSON_NUMBER.matcher(token).matches();
              if (JsonWriter.isValidJsonNumber(token) != expected) {
                throw new AssertionError("Grammar mismatch: " + token);
              }
              checked++;
            }
          }
        }
      }
    }

    String[] valid = {
      "0", "-0", "0.0", "-0.01", "0e0", "-0E+01", "1", "-1", "10", "-10",
      "11", "100", "1234567890", "10.01", "-123.45e-67", "10E+09",
      "1" + "0".repeat(10000), "-0." + "0".repeat(10000) + "1e+12345"
    };
    String[] invalid = {
      "", "-", "+0", "+1", "00", "01", "-00", "-01", "0123", "-0123",
      "00.1", "01e2", ".1", "-.1", "0.", "10.", "0e", "10e+", "-10E-",
      "1e+-1", "10e1.0", "10x", " 0", "0 ", "10\n", "1,0", "0x10",
      "\u0660", "1\u0660", "0.\u0660", "1e\u0660", "1\u0000"
    };
    int writes = 0;
    for (Strictness strictness : Strictness.values()) {
      for (String token : valid) {
        StringWriter output = new StringWriter();
        try (JsonWriter writer = new JsonWriter(output)) {
          writer.setStrictness(strictness);
          writer.value(new LazilyParsedNumber(token));
        }
        if (!output.toString().equals(token)) {
          throw new AssertionError("Changed valid token in " + strictness + ": " + token);
        }
        writes++;
      }
      for (String token : invalid) {
        StringWriter output = new StringWriter();
        JsonWriter writer = new JsonWriter(output);
        writer.setStrictness(strictness);
        try {
          writer.value(new LazilyParsedNumber(token));
          throw new AssertionError("Accepted invalid token in " + strictness + ": " + token);
        } catch (IllegalArgumentException expected) {
          if (!output.toString().isEmpty()) {
            throw new AssertionError("Wrote invalid token: " + token);
          }
        }
        // Verify rejection did not advance the writer's value state.
        writer.value(new LazilyParsedNumber("0"));
        writer.close();
        if (!output.toString().equals("0")) {
          throw new AssertionError("Writer state changed after rejecting: " + token);
        }
        writes++;
      }
    }
    System.out.println("Passed " + checked + " grammar comparisons and " + writes
        + " writer checks across all strictness modes.");
  }
}
