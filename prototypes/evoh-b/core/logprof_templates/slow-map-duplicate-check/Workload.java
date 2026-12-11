import com.google.gson.Gson;
import com.google.gson.reflect.TypeToken;
import java.util.Map;

/** Benchmark: Gson.fromJson of JSON objects into Map<String, Integer> (table mode) or a hot loop. */
public final class MapLoadBenchmark {
  private static final Gson GSON = new Gson();
  private static final TypeToken<Map<String, Integer>> MAP = new TypeToken<Map<String, Integer>>() {};
  private static long sink;

  private static String object(int size) {
    StringBuilder json = new StringBuilder(size * 16 + 2).append('{');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append("\"key").append(i).append("\":").append(i);
    }
    return json.append('}').toString();
  }

  public static void main(String[] args) {
    if (args[0].equals("table")) {
      long capMs = Long.parseLong(args[1]);
      System.out.println("# Gson.fromJson(json, new TypeToken<Map<String, Integer>>() {})");
      System.out.println("# one run per size, wall-clock milliseconds, JDK " + Runtime.version().feature());
      System.out.printf("%10s %12s %12s%n", "entries", "ms", "json chars");
      for (int k = 2; k < args.length; k++) {
        int size = Integer.parseInt(args[k]);
        String json = object(size);
        long t0 = System.nanoTime();
        sink += GSON.fromJson(json, MAP).size();
        long ms = (System.nanoTime() - t0) / 1_000_000;
        System.out.printf("%10d %12d %12d%n", size, ms, json.length());
        if (ms > capMs) {
          System.out.println("# stopped: a run exceeded " + capMs + " ms");
          break;
        }
      }
    } else {
      long until = System.nanoTime() + Long.parseLong(args[1]) * 1_000_000_000L;
      int size = Integer.parseInt(args[2]);
      String json = object(size);
      int runs = 0;
      do {
        sink += GSON.fromJson(json, MAP).size();
        runs++;
      } while (System.nanoTime() < until);
      System.out.println("runs=" + runs + " size=" + size + " sink=" + sink);
    }
  }
}
