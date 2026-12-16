import com.google.gson.stream.JsonReader;
import java.io.IOException;
import java.io.StringReader;

/** Benchmark: JsonReader.nextString on long strings with frequent escapes (table mode) or a hot loop. */
public final class EscapedStringBenchmark {
  private static long sink;

  private static String document(int repeats) {
    StringBuilder json = new StringBuilder(repeats * 4 + 2).append('"');
    for (int i = 0; i < repeats; i++) {
      json.append("ab\\n");
    }
    return json.append('"').toString();
  }

  private static int read(String json) throws IOException {
    JsonReader reader = new JsonReader(new StringReader(json));
    return reader.nextString().length();
  }

  public static void main(String[] args) throws IOException {
    if (args[0].equals("table")) {
      long capMs = Long.parseLong(args[1]);
      System.out.println("# JsonReader.nextString() of one JSON string value made of \"ab\\n\" repeated");
      System.out.println("# one run per size, wall-clock milliseconds, JDK " + Runtime.version().feature());
      System.out.printf("%12s %12s %12s%n", "json chars", "escapes", "ms");
      for (int k = 2; k < args.length; k++) {
        int repeats = Integer.parseInt(args[k]);
        String json = document(repeats);
        long t0 = System.nanoTime();
        sink += read(json);
        long ms = (System.nanoTime() - t0) / 1_000_000;
        System.out.printf("%12d %12d %12d%n", json.length(), repeats, ms);
        if (ms > capMs) {
          System.out.println("# stopped: a run exceeded " + capMs + " ms");
          break;
        }
      }
    } else {
      long until = System.nanoTime() + Long.parseLong(args[1]) * 1_000_000_000L;
      String json = document(Integer.parseInt(args[2]));
      int runs = 0;
      do {
        sink += read(json);
        runs++;
      } while (System.nanoTime() < until);
      System.out.println("runs=" + runs + " sink=" + sink);
    }
  }
}
