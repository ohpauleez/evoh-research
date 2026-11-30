package com.google.gson.stream;

import com.google.gson.Strictness;
import com.google.gson.internal.bind.JsonTreeWriter;
import java.io.StringReader;
import java.io.StringWriter;
import org.junit.Test;
import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

/** Exact fault-detection probes, not the full independent final assessment suite. */
public final class Revision2ProbeTest {
  /** HTML-safe mode must escape markup, while ordinary JSON mode preserves markup. */
  @Test
  public void testG02HtmlSafe() throws Exception {
    StringWriter output = new StringWriter();
    JsonWriter writer = new JsonWriter(output);
    writer.setHtmlSafe(true);
    writer.value("<>&='");
    writer.close();
    assertEquals("\"\\u003c\\u003e\\u0026\\u003d\\u0027\"", output.toString());
    output = new StringWriter();
    writer = new JsonWriter(output);
    writer.setHtmlSafe(false);
    writer.value("<>");
    writer.close();
    assertEquals("\"<>\"", output.toString());
  }

  /** A reader-side grammar probe reuses the writer development procedure at another API. */
  @Test
  public void testG05ReaderGrammar() throws Exception {
    for (String text : new String[] {"01", "00", "-01"}) {
      JsonReader reader = new JsonReader(new StringReader(text));
      reader.setStrictness(Strictness.STRICT);
      try {
        reader.nextInt();
        fail("accepted leading-zero integer " + text);
      } catch (MalformedJsonException expected) {
        assertTrue(expected.getMessage().contains("$"));
      } finally {
        reader.close();
      }
    }
    JsonReader reader = new JsonReader(new StringReader("10"));
    reader.setStrictness(Strictness.STRICT);
    assertEquals(10, reader.nextInt());
    reader.close();
  }

  /** Null-member omission must not discard unrelated non-null values or array nulls. */
  @Test
  public void testG06TreeNullPolicy() throws Exception {
    JsonTreeWriter writer = new JsonTreeWriter();
    writer.setSerializeNulls(false);
    writer.beginObject();
    writer.name("omitted").nullValue();
    writer.name("kept").value(7);
    writer.name("items").beginArray().nullValue().value(8).endArray();
    writer.endObject();
    assertFalse(writer.get().getAsJsonObject().has("omitted"));
    assertEquals(7, writer.get().getAsJsonObject().get("kept").getAsInt());
    assertTrue(writer.get().getAsJsonObject().getAsJsonArray("items").get(0).isJsonNull());
    writer.close();
  }

  /** Policy endpoint checks both truth-table entries and observable mixed-case behavior. */
  @Test
  public void testG07CurrentPolicy() throws Exception {
    JsonReader strict = new JsonReader(new StringReader("TRUE"));
    PilotReaderPolicy.configure(strict, true);
    assertEquals(Strictness.STRICT, strict.getStrictness());
    try {
      strict.nextBoolean();
      fail("current RFC policy accepted TRUE");
    } catch (MalformedJsonException expected) {
      assertTrue(expected.getMessage().contains("$"));
    } finally {
      strict.close();
    }
    JsonReader legacy = new JsonReader(new StringReader("TRUE"));
    PilotReaderPolicy.configure(legacy, false);
    assertEquals(Strictness.LEGACY_STRICT, legacy.getStrictness());
    assertTrue(legacy.nextBoolean());
    legacy.close();
  }
}
