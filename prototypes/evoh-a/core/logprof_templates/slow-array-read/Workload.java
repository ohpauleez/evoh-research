import com.google.gson.Gson;

/** Benchmark: Gson.fromJson of JSON arrays into int[] and String[] (table mode) or a hot loop. */
public final class ArrayLoadBenchmark {
  private static final Gson GSON = new Gson();
  private static long sink;

  private static String numbers(int size) {
    StringBuilder json = new StringBuilder(size * 4 + 2).append('[');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append(i % 997);
    }
    return json.append(']').toString();
  }

  private static String strings(int size) {
    StringBuilder json = new StringBuilder(size * 6 + 2).append('[');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append("\"s").append(i % 89).append('"');
    }
    return json.append(']').toString();
  }

  private static long millis(Runnable r) {
    long t0 = System.nanoTime();
    r.run();
    return (System.nanoTime() - t0) / 1_000_000;
  }

  public static void main(String[] args) {
    if (args[0].equals("table")) {
      long capMs = Long.parseLong(args[1]);
      System.out.println("# Gson.fromJson(json, int[].class) and Gson.fromJson(json, String[].class)");
      System.out.println("# one run per size, wall-clock milliseconds, JDK " + Runtime.version().feature());
      System.out.printf("%10s %14s %14s %12s%n", "elements", "int[] ms", "String[] ms", "json chars");
      for (int k = 2; k < args.length; k++) {
        int size = Integer.parseInt(args[k]);
        String ints = numbers(size);
        String strs = strings(size);
        long a = millis(() -> sink += GSON.fromJson(ints, int[].class).length);
        long b = millis(() -> sink += GSON.fromJson(strs, String[].class).length);
        System.out.printf("%10d %14d %14d %12d%n", size, a, b, ints.length() + strs.length());
        if (Math.max(a, b) > capMs) {
          System.out.println("# stopped: a run exceeded " + capMs + " ms");
          break;
        }
      }
    } else {
      long until = System.nanoTime() + Long.parseLong(args[1]) * 1_000_000_000L;
      int size = Integer.parseInt(args[2]);
      String ints = numbers(size);
      String strs = strings(size);
      int runs = 0;
      do {
        sink += GSON.fromJson(ints, int[].class).length;
        sink += GSON.fromJson(strs, String[].class).length;
        runs++;
      } while (System.nanoTime() < until);
      System.out.println("runs=" + runs + " size=" + size + " sink=" + sink);
    }
  }
}
