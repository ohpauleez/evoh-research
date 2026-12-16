package com.google.gson.stream;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import java.io.IOException;
import java.io.StringWriter;
import org.junit.Test;

/** Writing long strings that need many escapes must take time linear in the string length. */
public class JsonWriterLongStringTest {
  private static String repeat(String s, int times) {
    StringBuilder out = new StringBuilder(s.length() * times);
    for (int i = 0; i < times; i++) {
      out.append(s);
    }
    return out.toString();
  }

  @Test(timeout = 10_000)
  public void testWriteLongStringWithManyEscapes() throws IOException {
    int repeats = 600_000;
    StringWriter out = new StringWriter();
    JsonWriter writer = new JsonWriter(out);
    writer.value(repeat("ab\n", repeats));
    writer.close();
    String json = out.toString();
    assertThat(json).hasLength(2 + repeats * 4);
    assertThat(json).startsWith("\"ab\\nab\\n");
  }

  @Test(timeout = 10_000)
  public void testGsonRoundTripOfLongQuotedText() {
    Gson gson = new Gson();
    String text = repeat("say \"hi\"\t", 150_000);
    String json = gson.toJson(text);
    assertThat(gson.fromJson(json, String.class)).isEqualTo(text);
  }

  @Test
  public void testShortStrings() throws IOException {
    StringWriter out = new StringWriter();
    JsonWriter writer = new JsonWriter(out);
    writer.beginArray();
    writer.value("plain");
    writer.value("tab\there");
    writer.value("\u2028");
    writer.endArray();
    writer.close();
    assertThat(out.toString()).isEqualTo("[\"plain\",\"tab\\there\",\"\\u2028\"]");
  }
}
