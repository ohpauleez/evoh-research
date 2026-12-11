import com.google.gson.Gson;
import java.util.LinkedHashMap;
import java.util.Map;

/** Simulated log shipper: serializes records holding long multi-line messages with Gson. */
public final class LogShipper {
  private static final Gson GSON = new Gson();
  private static long sink;

  private static String message(int lines) {
    StringBuilder text = new StringBuilder(lines * 40);
    for (int i = 0; i < lines; i++) {
      text.append("\tat app.Worker.step").append(i % 50).append("(Worker.java:").append(i % 900).append(")\n");
    }
    return text.toString();
  }

  public static void main(String[] args) {
    long until = System.nanoTime() + Long.parseLong(args[1]) * 1_000_000_000L;
    String text = message(Integer.parseInt(args[2]));
    int runs = 0;
    do {
      Map<String, Object> record = new LinkedHashMap<>();
      record.put("level", "ERROR");
      record.put("logger", "app.Worker");
      record.put("message", text);
      sink += GSON.toJson(record).length();
      runs++;
    } while (System.nanoTime() < until);
    System.out.println("records=" + runs + " chars=" + sink);
  }
}
