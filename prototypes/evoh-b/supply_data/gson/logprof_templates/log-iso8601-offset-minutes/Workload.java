import com.google.gson.Gson;
import com.google.gson.JsonSyntaxException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;

/** Simulated room-booking sync: imports bookings from regional calendars and checks rooms. */
public final class RoomBookingSync {
  static final class Booking {
    String id;
    String room;
    String organizer;
    Date start;
    Date end;
  }

  private static final String[][] OFFICES = {
    {"lon", "+00:00"}, {"ber", "+01:00"}, {"nyc", "-05:00"}, {"sfo", "-08:00"}, {"blr", "+05:30"},
    {"sjn", "-03:30"}, {"adl", "+10:30"}, {"tok", "+09:00"}, {"ktm", "+05:45"}, {"dub", "Z"},
  };
  private static final String[][] WHOLE_HOUR = {OFFICES[0], OFFICES[1], OFFICES[2], OFFICES[3], OFFICES[7], OFFICES[9]};
  private static final DateTimeFormatter LOG_TIME =
      DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSS").withZone(ZoneOffset.UTC);
  private static long clock = Instant.parse("2026-12-01T03:00:00Z").toEpochMilli();
  private static final Random NOISE = new Random(5);

  private static void log(String level, String logger, String message) {
    clock += 1 + NOISE.nextInt(11);
    System.out.println(LOG_TIME.format(Instant.ofEpochMilli(clock)) + " " + level + " [" + logger + "] " + message);
  }

  private static String local(Instant t, String offset) {
    ZoneOffset zo = offset.equals("Z") ? ZoneOffset.UTC : ZoneOffset.of(offset);
    String s = OffsetDateTime.ofInstant(t, zo).format(DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss"));
    return s + offset;
  }

  public static void main(String[] args) {
    int rooms = Integer.parseInt(args[0]);
    Random rnd = new Random(20261201L);
    Gson gson = new Gson();
    log("INFO", "sync", "room booking sync started for " + LocalDate.of(2026, 12, 2) + " (" + rooms + " rooms, 10 regional calendars)");
    List<String> lines = new ArrayList<>();
    int n = 0;
    Instant dayStart = Instant.parse("2026-12-01T22:00:00Z");
    for (int r = 0; r < rooms; r++) {
      Instant t = dayStart.plusSeconds(60L * 15 * rnd.nextInt(12));
      int bookings = 4 + rnd.nextInt(9);
      for (int b = 0; b < bookings; b++) {
        t = t.plusSeconds(60L * 15 * rnd.nextInt(3));
        Instant end = t.plusSeconds(60L * 15 * (1 + rnd.nextInt(6)));
        // Most organizers sit in whole-hour offices; a few in Bangalore, St. John's, Adelaide, Kathmandu.
        String[] office = rnd.nextInt(12) == 0 ? OFFICES[4 + rnd.nextInt(3) + (rnd.nextInt(4) == 0 ? 2 : 0)] : WHOLE_HOUR[rnd.nextInt(WHOLE_HOUR.length)];
        n++;
        lines.add(String.format(
            "{\"id\":\"B-%05d\",\"room\":\"R-%03d\",\"organizer\":\"user%d@%s\",\"start\":\"%s\",\"end\":\"%s\"}",
            n, r, rnd.nextInt(400), office[0], local(t, office[1]), local(end, office[1])));
        t = end;
      }
    }
    Map<String, List<Booking>> byRoom = new LinkedHashMap<>();
    int page = 0;
    for (int i = 0; i < lines.size(); i++) {
      if (i % 200 == 0) {
        page++;
        log("INFO", "calendar-api", "GET /v3/bookings?page=" + page + " -> 200 (" + Math.min(200, lines.size() - i) + " items)");
        if (page % 4 == 0) {
          log("WARN", "calendar-api", "rate limited (429) on page " + page + ", retried after 750 ms");
        }
      }
      Booking b;
      try {
        b = gson.fromJson(lines.get(i), Booking.class);
      } catch (JsonSyntaxException e) {
        log("ERROR", "import", "cannot parse booking line " + i + ": " + e.getMessage());
        continue;
      }
      String raw = lines.get(i).replaceAll(".*\"start\":\"([^\"]+)\",\"end\":\"([^\"]+)\".*", "start=$1 end=$2");
      log("DEBUG", "import", b.id + " room=" + b.room + " organizer=" + b.organizer + " " + raw
          + " -> [" + b.start.toInstant() + ", " + b.end.toInstant() + ")");
      byRoom.computeIfAbsent(b.room, k -> new ArrayList<>()).add(b);
    }
    int conflicts = 0;
    for (Map.Entry<String, List<Booking>> e : byRoom.entrySet()) {
      List<Booking> list = e.getValue();
      list.sort(Comparator.comparing(x -> x.start));
      for (int k = 1; k < list.size(); k++) {
        Booking prev = list.get(k - 1);
        Booking cur = list.get(k);
        long overlap = prev.end.getTime() - cur.start.getTime();
        if (overlap > 0) {
          conflicts++;
          log("ERROR", "rooms", "room " + e.getKey() + " double-booked: " + cur.id + " (" + cur.organizer + ") overlaps "
              + prev.id + " (" + prev.organizer + ") by " + (overlap / 60000) + " min");
        }
      }
      if (rnd.nextInt(10) == 0) {
        log("INFO", "rooms", "room " + e.getKey() + ": " + list.size() + " bookings, utilisation " + (40 + rnd.nextInt(50)) + "%");
      }
    }
    log("INFO", "sync", "imported " + lines.size() + " bookings for " + byRoom.size() + " rooms");
    if (conflicts > 0) {
      log("ERROR", "sync", conflicts + " room conflicts found; sync aborted, calendars NOT updated");
    } else {
      log("INFO", "sync", "calendars updated");
    }
  }
}
