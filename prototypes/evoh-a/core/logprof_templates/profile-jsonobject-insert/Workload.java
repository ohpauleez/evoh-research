import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

/** Simulated config-snapshot service: parses large snapshot documents and looks up entries. */
public final class ConfigSnapshotService {
  private static long sink;

  private static String key(int i) {
    String digits = Integer.toString(i);
    return "feature." + "000000".substring(digits.length()) + digits;
  }

  private static String snapshot(int size) {
    StringBuilder json = new StringBuilder(size * 24 + 2).append('{');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append('"').append(key(i)).append("\":{\"on\":").append(i % 3 == 0).append('}');
    }
    return json.append('}').toString();
  }

  public static void main(String[] args) {
    long until = System.nanoTime() + Long.parseLong(args[1]) * 1_000_000_000L;
    int size = Integer.parseInt(args[2]);
    String json = snapshot(size);
    int runs = 0;
    do {
      JsonObject root = JsonParser.parseString(json).getAsJsonObject();
      for (int i = 0; i < size; i += 7) {
        sink += root.getAsJsonObject(key(i)).get("on").getAsBoolean() ? 1 : 0;
      }
      runs++;
    } while (System.nanoTime() < until);
    System.out.println("snapshots=" + runs + " entries=" + size + " enabled=" + sink);
  }
}
