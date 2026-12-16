import com.google.gson.stream.JsonReader;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.Random;
import java.util.zip.CRC32;

/** Simulated chat-archive consumer: reads JSON frames from a TCP stream and verifies checksums. */
public final class MessageConsumer {
  private static final DateTimeFormatter LOG_TIME =
      DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSS").withZone(ZoneOffset.UTC);
  private static long clock = Instant.parse("2026-12-01T06:30:00Z").toEpochMilli();
  private static final Random NOISE = new Random(11);
  private static final String[] WORDS = {
    "caf\u00e9", "na\u00efve", "\u00fcber", "r\u00e9sum\u00e9", "\u4e2d\u6587", "\u65e5\u672c\u8a9e", "ok", "ship",
    "build", "green", "tests", "merge", "deploy", "\u00a9 2026", "\u20ac 12,50", "price", "today", "\u00bfqu\u00e9?"
  };

  private static void log(String level, String logger, String message) {
    clock += 1 + NOISE.nextInt(15);
    StringBuilder line = new StringBuilder(LOG_TIME.format(Instant.ofEpochMilli(clock)));
    line.append(' ').append(level).append(" [").append(logger).append("] ");
    for (char c : message.toCharArray()) {
      if (c < 0x20 && c != '\n' && c != '\t') {
        line.append(String.format("\\x%02x", (int) c));  // the log appender escapes control characters
      } else {
        line.append(c);
      }
    }
    System.out.println(line);
  }

  /** Producer side: ASCII-only JSON (non-ASCII as \\uXXXX escapes). */
  private static String escape(String s) {
    StringBuilder out = new StringBuilder();
    for (char c : s.toCharArray()) {
      if (c == '"' || c == '\\') {
        out.append('\\').append(c);
      } else if (c < 0x20 || c > 0x7e) {
        out.append(String.format("\\u%04x", (int) c));
      } else {
        out.append(c);
      }
    }
    return out.toString();
  }

  private static long crc(String s) {
    CRC32 crc = new CRC32();
    crc.update(s.getBytes(StandardCharsets.UTF_8));
    return crc.getValue();
  }

  /** A socket input stream: returns the frame in TCP-segment-sized pieces. */
  static final class SegmentedStream extends InputStream {
    private final byte[] data;
    private final Random segments;
    private int pos;

    SegmentedStream(byte[] data, Random segments) {
      this.data = data;
      this.segments = segments;
    }

    @Override
    public int read() {
      return pos < data.length ? data[pos++] & 0xff : -1;
    }

    @Override
    public int read(byte[] b, int off, int len) {
      if (pos >= data.length) {
        return -1;
      }
      int segment = segments.nextInt(10) == 0 ? 1 + segments.nextInt(200) : 536 + segments.nextInt(925);
      int n = Math.min(Math.min(len, segment), data.length - pos);
      System.arraycopy(data, pos, b, off, n);
      pos += n;
      return n;
    }
  }

  public static void main(String[] args) throws IOException {
    int messages = Integer.parseInt(args[0]);
    Random rnd = new Random(424242L);
    Random segments = new Random(99L);
    log("INFO", "consumer", "connected to archive-feed.internal:7443 (tls, compression=off)");
    log("INFO", "consumer", "subscribed to topics chat.eu, chat.apac (from offset 1880200)");
    int ok = 0;
    int failed = 0;
    int mismatched = 0;
    for (int id = 1; id <= messages; id++) {
      StringBuilder text = new StringBuilder();
      int words = 20 + rnd.nextInt(180);
      for (int w = 0; w < words; w++) {
        text.append(WORDS[rnd.nextInt(WORDS.length)]).append(w % 13 == 12 ? "\n" : " ");
      }
      String user = WORDS[rnd.nextInt(6)] + "_" + rnd.nextInt(1000);
      String body = text.toString();
      String frame = "{\"id\":" + (1880200 + id) + ",\"user\":\"" + escape(user) + "\",\"text\":\"" + escape(body)
          + "\",\"crc\":" + crc(body) + "}";
      try (JsonReader reader = new JsonReader(new InputStreamReader(
          new SegmentedStream(frame.getBytes(StandardCharsets.US_ASCII), segments), StandardCharsets.UTF_8))) {
        long msgId = 0;
        String gotUser = null;
        String gotText = null;
        long gotCrc = 0;
        reader.beginObject();
        while (reader.hasNext()) {
          String name = reader.nextName();
          switch (name) {
            case "id":
              msgId = reader.nextLong();
              break;
            case "user":
              gotUser = reader.nextString();
              break;
            case "text":
              gotText = reader.nextString();
              break;
            case "crc":
              gotCrc = reader.nextLong();
              break;
            default:
              reader.skipValue();
          }
        }
        reader.endObject();
        if (crc(gotText) != gotCrc) {
          mismatched++;
          log("ERROR", "archive", "message " + msgId + " from " + gotUser + ": checksum mismatch (expected crc=" + gotCrc
              + ", computed=" + crc(gotText) + ", " + gotText.length() + " chars); message quarantined");
        } else {
          ok++;
          log("DEBUG", "archive", "message " + msgId + " from " + gotUser + " stored (" + gotText.length() + " chars)");
        }
      } catch (IOException | RuntimeException e) {
        failed++;
        StringWriter trace = new StringWriter();
        e.printStackTrace(new PrintWriter(trace));
        log("ERROR", "consumer", "failed to decode frame for message " + (1880200 + id) + " (" + frame.length() + " bytes)\n"
            + trace.toString().trim());
      }
      if (id % 250 == 0) {
        log("INFO", "consumer", "offset " + (1880200 + id) + ": stored=" + ok + " quarantined=" + mismatched + " failed=" + failed);
      }
      if (id % 700 == 0) {
        log("WARN", "consumer", "consumer lag 1.4s above threshold; requesting rebalance");
        log("WARN", "auth", "token refresh returned 503, retrying in 2s");
      }
    }
    log("INFO", "consumer", "batch done: stored=" + ok + " quarantined=" + mismatched + " failed=" + failed);
    if (failed + mismatched > 0) {
      log("ERROR", "consumer", (failed + mismatched) + " of " + messages + " messages could not be archived; batch marked FAILED");
    }
  }
}
