package com.google.gson.stream;

import static com.google.common.truth.Truth.assertThat;

import java.io.IOException;
import java.io.StringReader;
import org.junit.Test;

/** Reading long strings with many escape sequences must take time linear in the string length. */
public class JsonReaderLongStringTest {
  private static String quoted(String jsonContent, int repeats) {
    StringBuilder json = new StringBuilder(jsonContent.length() * repeats + 2).append('"');
    for (int i = 0; i < repeats; i++) {
      json.append(jsonContent);
    }
    return json.append('"').toString();
  }

  @Test(timeout = 10_000)
  public void testLongStringWithManyEscapes() throws IOException {
    int repeats = 400_000;
    JsonReader reader = new JsonReader(new StringReader(quoted("ab\\n", repeats)));
    String value = reader.nextString();
    assertThat(value).hasLength(repeats * 3);
    assertThat(value).startsWith("ab\nab\n");
    assertThat(value).endsWith("ab\n");
  }

  @Test(timeout = 10_000)
  public void testLongStringWithManyUnicodeEscapes() throws IOException {
    int repeats = 300_000;
    JsonReader reader = new JsonReader(new StringReader("[" + quoted("x\\u00e9", repeats) + "]"));
    reader.beginArray();
    String value = reader.nextString();
    reader.endArray();
    assertThat(value).hasLength(repeats * 2);
    assertThat(value).startsWith("x\u00e9x\u00e9");
  }

  @Test
  public void testShortStrings() throws IOException {
    JsonReader reader = new JsonReader(new StringReader("[\"a\\tb\", \"\", \"plain\", \"\\u0041\"]"));
    reader.beginArray();
    assertThat(reader.nextString()).isEqualTo("a\tb");
    assertThat(reader.nextString()).isEmpty();
    assertThat(reader.nextString()).isEqualTo("plain");
    assertThat(reader.nextString()).isEqualTo("A");
    reader.endArray();
  }
}
