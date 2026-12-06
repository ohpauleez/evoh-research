import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonParser;

/** Simulated metrics loader: parses large JSON arrays of samples into trees and aggregates them. */
public final class MetricsTreeLoader {
  private static double sink;

  private static String samples(int size) {
    StringBuilder json = new StringBuilder(size * 8 + 2).append('[');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append((i * 37) % 1000).append('.').append(i % 10);
    }
    return json.append(']').toString();
  }

  public static void main(String[] args) {
    long until = System.nanoTime() + Long.parseLong(args[1]) * 1_000_000_000L;
    int size = Integer.parseInt(args[2]);
    String json = samples(size);
    int runs = 0;
    do {
      JsonArray array = JsonParser.parseString(json).getAsJsonArray();
      double sum = 0;
      for (JsonElement e : array) {
        sum += e.getAsDouble();
      }
      sink += sum / array.size();
      runs++;
    } while (System.nanoTime() < until);
    System.out.println("batches=" + runs + " samples=" + size + " mean=" + (sink / runs));
  }
}
