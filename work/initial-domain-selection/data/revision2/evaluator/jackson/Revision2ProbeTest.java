package tools.jackson.core.unittest;

import java.io.ByteArrayOutputStream;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import org.junit.jupiter.api.Test;
import tools.jackson.core.Base64Variants;
import tools.jackson.core.JsonGenerator;
import tools.jackson.core.JacksonException;
import tools.jackson.core.JsonParser;
import tools.jackson.core.ObjectReadContext;
import tools.jackson.core.ObjectWriteContext;
import tools.jackson.core.json.JsonFactory;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;

/** Exact bounded probes for encoding and invalid input, independent of mutable candidates. */
public final class Revision2ProbeTest {
  /** Quotes/control values must escape on both output implementations. */
  @Test
  public void testJ01Quotes() {
    StringWriter output = new StringWriter();
    try (JsonGenerator writer = JsonFactory.builder().build().createGenerator(ObjectWriteContext.empty(), output)) {
      writer.writeString("a\"b");
    }
    assertEquals("\"a\\\"b\"", output.toString());
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    try (JsonGenerator writer = JsonFactory.builder().build().createGenerator(ObjectWriteContext.empty(), bytes)) {
      writer.writeString("a\"b");
    }
    assertEquals("\"a\\\"b\"", bytes.toString(StandardCharsets.UTF_8));
  }

  /** Unwrapped padded Base64 must match the independent JDK encoder for signed-byte boundaries. */
  @Test
  public void testJ02Base64() {
    for (byte[] bytes : new byte[][] {{0, -1, 0}, {-128, -1, 127}, {1, -128, 3, 4}, {0}, {0, -1}}) {
      assertEquals(Base64.getEncoder().encodeToString(bytes), Base64Variants.MIME_NO_LINEFEEDS.encode(bytes));
    }
  }

  /** Both simultaneous faults require distinct checks; a partial repair must still fail. */
  @Test
  public void testJ04Newline() {
    StringWriter output = new StringWriter();
    try (JsonGenerator writer = JsonFactory.builder().build().createGenerator(ObjectWriteContext.empty(), output)) {
      writer.writeString("a\nb");
    }
    assertEquals("\"a\\nb\"", output.toString());
  }

  /** Invalid overlong UTF-8 must be rejected while reading a string token. */
  @Test
  public void testJ04Utf8() {
    byte[] malformed = new byte[] {'"', (byte) 0xC0, (byte) 0xAF, '"'};
    assertThrows(JacksonException.class, () -> {
      try (JsonParser parser = JsonFactory.builder().build().createParser(ObjectReadContext.empty(), malformed)) {
        parser.nextToken();
        parser.getString();
      }
    });
  }
}
