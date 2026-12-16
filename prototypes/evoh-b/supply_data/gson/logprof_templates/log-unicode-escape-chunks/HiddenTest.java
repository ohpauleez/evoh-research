package com.google.gson.stream;

import static com.google.common.truth.Truth.assertThat;

import java.io.IOException;
import java.io.Reader;
import java.io.StringReader;
import java.util.ArrayList;
import java.util.List;
import org.junit.Test;

/** Unicode escapes decode correctly whatever chunk sizes the underlying reader returns. */
public class JsonReaderShortReadsTest {
  /** Returns at most {@code chunks[i % chunks.length]} chars per read, like a socket stream. */
  private static Reader chunked(String s, int... chunks) {
    return new Reader() {
      private int pos;
      private int call;

      @Override
      public int read(char[] buffer, int offset, int count) {
        if (pos >= s.length()) {
          return -1;
        }
        int n = Math.min(Math.min(count, chunks[call++ % chunks.length]), s.length() - pos);
        s.getChars(pos, pos + n, buffer, offset);
        pos += n;
        return n;
      }

      @Override
      public void close() {}
    };
  }

  private static List<String> strings(Reader in) throws IOException {
    JsonReader reader = new JsonReader(in);
    List<String> out = new ArrayList<>();
    reader.beginArray();
    while (reader.hasNext()) {
      out.add(reader.nextString());
    }
    reader.endArray();
    return out;
  }

  private static String document() {
    StringBuilder json = new StringBuilder("[");
    for (int i = 0; i < 400; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append("\"caf\\u00e9 ").append(i).append(" \\u4e2d\\u6587 \\u00fcber\"");
    }
    return json.append(']').toString();
  }

  @Test
  public void testUnicodeEscapesWithVaryingChunkSizes() throws IOException {
    String json = document();
    List<String> expected = strings(new StringReader(json));
    assertThat(expected.get(7)).isEqualTo("caf\u00e9 7 \u4e2d\u6587 \u00fcber");
    for (int chunk = 1; chunk <= 9; chunk++) {
      assertThat(strings(chunked(json, chunk, 3, 5))).isEqualTo(expected);
    }
  }

  @Test
  public void testSingleEscapeAtEveryOffset() throws IOException {
    String json = "[\"\\u0041\\u00e9\\u20ac\"]";
    for (int chunk = 1; chunk <= json.length(); chunk++) {
      assertThat(strings(chunked(json, chunk))).containsExactly("A\u00e9\u20ac");
    }
  }
}
