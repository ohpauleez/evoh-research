import com.google.gson.Gson;
import com.google.gson.JsonSyntaxException;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Random;

/** Simulated nightly click-stream pipeline: ingests JSON events, checks per-session step timing. */
public final class EventPipeline {
  static final class Event {
    String session;
    int seq;
    String type;
    Date ts;
  }

  private static final String[] STEPS = {"landing", "search", "view", "cart", "checkout", "pay", "confirm"};
  private static final DateTimeFormatter LOG_TIME =
      DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSS").withZone(ZoneOffset.UTC);
  private static long clock = Instant.parse("2026-11-30T02:00:00Z").toEpochMilli();
  private static final Random NOISE = new Random(7);

  private static void log(String level, String logger, String message) {
    clock += 1 + NOISE.nextInt(9);
    System.out.println(LOG_TIME.format(Instant.ofEpochMilli(clock)) + " " + level + " [" + logger + "] " + message);
  }

  /** ISO 8601 with the fraction trimmed of trailing zeros, as the mobile SDK producers emit it. */
  private static String iso(long millis) {
    String base = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss").withZone(ZoneOffset.UTC).format(Instant.ofEpochMilli(millis));
    int ms = (int) (millis % 1000);
    if (ms == 0) {
      return base + "Z";
    }
    String frac = String.format("%03d", ms);
    while (frac.endsWith("0")) {
      frac = frac.substring(0, frac.length() - 1);
    }
    return base + "." + frac + "Z";
  }

  public static void main(String[] args) {
    int sessions = Integer.parseInt(args[0]);
    Random rnd = new Random(20261130L);
    Gson gson = new Gson();
    log("INFO", "pipeline", "nightly funnel job started (sessions window 2026-11-29T00:00Z/P1D)");
    log("INFO", "config", "loaded 14 settings from /etc/funnel/job.properties");
    List<String> lines = new ArrayList<>();
    long start = Instant.parse("2026-11-29T08:00:00Z").toEpochMilli();
    for (int s = 0; s < sessions; s++) {
      long t = start + rnd.nextInt(36_000_000);
      int steps = 3 + rnd.nextInt(STEPS.length - 2);
      for (int i = 0; i < steps; i++) {
        t += 40 + rnd.nextInt(2400);
        if (rnd.nextInt(12) == 0) {
          t -= t % 10;  // some producers only have centisecond clocks
        }
        lines.add(String.format("{\"session\":\"s-%05d\",\"seq\":%d,\"type\":\"%s\",\"ts\":\"%s\"}", s, i, STEPS[i], iso(t)));
      }
    }
    int shard = 0;
    int negative = 0;
    int sessionsWithNegative = 0;
    List<Event> current = new ArrayList<>();
    for (int i = 0; i <= lines.size(); i++) {
      if (i % 250 == 0 && i < lines.size()) {
        shard++;
        log("INFO", "ingest", String.format("reading shard events-%03d.jsonl (%d lines)", shard, Math.min(250, lines.size() - i)));
        if (shard % 5 == 0) {
          log("WARN", "s3", "slow read on events-" + String.format("%03d", shard) + ".jsonl: 1830 ms (retry 1 succeeded)");
        }
      }
      Event e = null;
      if (i < lines.size()) {
        try {
          e = gson.fromJson(lines.get(i), Event.class);
        } catch (JsonSyntaxException ex) {
          log("ERROR", "ingest", "bad event line " + i + ": " + ex.getMessage());
          continue;
        }
        String raw = lines.get(i).replaceAll(".*\"ts\":\"([^\"]+)\".*", "$1");
        log("DEBUG", "ingest", "session=" + e.session + " seq=" + e.seq + " type=" + e.type + " ts=" + raw + " parsed=" + e.ts.toInstant());
      }
      if (e == null || (!current.isEmpty() && !current.get(0).session.equals(e.session))) {
        boolean bad = false;
        for (int k = 1; k < current.size(); k++) {
          long d = current.get(k).ts.getTime() - current.get(k - 1).ts.getTime();
          if (d < 0) {
            negative++;
            bad = true;
            log("WARN", "funnel", "session " + current.get(k).session + ": step " + current.get(k - 1).type + " -> " + current.get(k).type
                + " has negative duration " + d + " ms (seq " + (k - 1) + " -> " + k + ")");
          }
        }
        if (bad) {
          sessionsWithNegative++;
        }
        if (!current.isEmpty() && rnd.nextInt(40) == 0) {
          log("INFO", "funnel", "session " + current.get(0).session + " abandoned at " + current.get(current.size() - 1).type);
        }
        current.clear();
      }
      if (e != null) {
        current.add(e);
      }
      if (i % 1000 == 999) {
        log("INFO", "gc", "heap 412M/1024M after young collection (pause 6 ms)");
      }
    }
    log("INFO", "funnel", "processed " + lines.size() + " events in " + sessions + " sessions");
    if (negative > 0) {
      log("ERROR", "report", sessionsWithNegative + " of " + sessions + " sessions have negative step durations ("
          + negative + " steps); funnel report NOT published");
      log("ERROR", "pipeline", "nightly funnel job failed: data validation errors");
    } else {
      log("INFO", "report", "funnel report published");
    }
  }
}
