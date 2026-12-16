import com.google.gson.Gson;
import com.google.gson.JsonSyntaxException;
import com.google.gson.annotations.SerializedName;
import java.lang.reflect.Field;
import java.math.BigDecimal;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Random;

/** Simulated nightly card-settlement reconciliation: ingests acquirer feeds, validates, settles. */
public final class SettlementReconciler {
  enum Status {
    @SerializedName("settled")
    SETTLED,
    @SerializedName(value = "refunded", alternate = {"reversed"})
    REFUNDED,
    @SerializedName(value = "chargeback", alternate = {"cb"})
    CHARGEBACK,
    @SerializedName("pending")
    PENDING
  }

  static final class Txn {
    String txn;
    String merchant;
    Status status;
    BigDecimal amount;
    String currency;
    Date authorizedAt;
    Date capturedAt;
  }

  private static final String[] SOURCES = {"acq-eu-1", "acq-eu-2", "web-checkout", "mobile-sdk", "pos-eu-3", "pos-legacy-gw"};
  private static final int[] SOURCE_WEIGHTS = {26, 22, 18, 14, 16, 4};
  private static final String[] CURRENCIES = {"EUR", "EUR", "EUR", "GBP", "SEK", "CHF"};
  private static final DateTimeFormatter LOG_TIME =
      DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSS").withZone(ZoneOffset.UTC);
  private static final DateTimeFormatter ISO_SECONDS =
      DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss").withZone(ZoneOffset.UTC);
  private static long clock = Instant.parse("2026-12-01T01:30:00Z").toEpochMilli();
  private static final Random NOISE = new Random(11);

  private static void log(String level, String logger, String message) {
    clock += 1 + NOISE.nextInt(7);
    System.out.println(LOG_TIME.format(Instant.ofEpochMilli(clock)) + " " + level + " [" + logger + "] " + message);
  }

  /** Timestamp as each feed's producer writes it. */
  private static String iso(String source, long millis) {
    String base = ISO_SECONDS.format(Instant.ofEpochMilli(millis));
    int ms = (int) (millis % 1000);
    switch (source) {
      case "web-checkout":
      case "pos-legacy-gw":
        return base + "Z";
      case "pos-eu-3":
        return base + "." + String.format("%02d", ms / 10) + "Z";  // centisecond terminal clocks
      case "mobile-sdk": {
        if (ms == 0) {
          return base + "Z";
        }
        String frac = String.format("%03d", ms);
        while (frac.endsWith("0")) {
          frac = frac.substring(0, frac.length() - 1);
        }
        return base + "." + frac + "Z";
      }
      default:
        return base + "." + String.format("%03d", ms) + "Z";
    }
  }

  private static String schema() {
    StringBuilder out = new StringBuilder();
    for (Field f : Status.class.getDeclaredFields()) {
      SerializedName name = f.getAnnotation(SerializedName.class);
      if (!f.isEnumConstant() || name == null) {
        continue;
      }
      out.append(out.length() == 0 ? "" : ", ").append(name.value());
      if (name.alternate().length > 0) {
        out.append(" (legacy: ").append(String.join(", ", name.alternate())).append(')');
      }
    }
    return out.toString();
  }

  private static String field(String json, String name) {
    int i = json.indexOf("\"" + name + "\":");
    int start = i + name.length() + 3;
    if (json.charAt(start) == '"') {
      return json.substring(start + 1, json.indexOf('"', start + 1));
    }
    int end = start;
    while (end < json.length() && ",}".indexOf(json.charAt(end)) < 0) {
      end++;
    }
    return json.substring(start, end);
  }

  public static void main(String[] args) {
    int count = Integer.parseInt(args[0]);
    Random rnd = new Random(20261201L);
    Gson gson = new Gson();
    log("INFO", "job", "nightly settlement reconciliation started (business date 2026-11-30, cutoff 2026-12-01T00:00Z)");
    log("INFO", "config", "loaded 23 settings from /etc/settlement/recon.properties");
    log("INFO", "schema", "settlement-record v12: status values " + schema());
    log("INFO", "fx", "loaded 31 reference rates (ECB 2026-11-30)");
    log("WARN", "fx", "reference rate for SEK is 26 h old; using cached value");

    List<String[]> lines = new ArrayList<>();
    long day = Instant.parse("2026-11-30T06:00:00Z").toEpochMilli();
    for (int i = 0; i < count; i++) {
      int pick = rnd.nextInt(100);
      int s = 0;
      while (pick >= SOURCE_WEIGHTS[s]) {
        pick -= SOURCE_WEIGHTS[s];
        s++;
      }
      String source = SOURCES[s];
      long auth = day + rnd.nextInt(64_800_000);
      long capt = auth + 180 + rnd.nextInt(source.startsWith("pos") ? 2_400 : 40_000);
      int roll = rnd.nextInt(1000);
      String status;
      boolean negative = false;
      if (roll < 52) {
        status = source.equals("pos-legacy-gw") ? "reversed" : "refunded";
        negative = true;
      } else if (roll < 56) {
        status = source.equals("pos-legacy-gw") ? "cb" : "chargeback";
        negative = true;
      } else if (roll < 75) {
        status = "pending";
      } else {
        status = "settled";
      }
      long cents = 150 + rnd.nextInt(rnd.nextInt(10) == 0 ? 250_000 : 9_000);
      String amount = (negative ? "-" : "") + (cents / 100) + "." + String.format("%02d", cents % 100);
      String currency = CURRENCIES[rnd.nextInt(CURRENCIES.length)];
      String json = String.format(
          "{\"txn\":\"T-%07d\",\"merchant\":\"M-%04d\",\"status\":\"%s\",\"amount\":%s,\"currency\":\"%s\","
              + "\"authorizedAt\":\"%s\",\"capturedAt\":\"%s\"}",
          3_100_000 + i, 1000 + rnd.nextInt(3000), status, amount, currency, iso(source, auth), iso(source, capt));
      lines.add(new String[] {source, json});
    }

    int shard = 0;
    int settled = 0;
    int refunded = 0;
    int chargebacks = 0;
    int pending = 0;
    int quarantined = 0;
    int badTimestamps = 0;
    int rejected = 0;
    BigDecimal net = BigDecimal.ZERO;
    for (int i = 0; i < lines.size(); i++) {
      if (i % 500 == 0) {
        shard++;
        log("INFO", "ingest", String.format("reading feed batch settle-%03d.jsonl (%d records)", shard, Math.min(500, lines.size() - i)));
        if (shard % 3 == 0) {
          log("WARN", "s3", String.format("slow read on settle-%03d.jsonl: %d ms (retry 1 succeeded)", shard, 1400 + rnd.nextInt(900)));
        }
      }
      String source = lines.get(i)[0];
      String json = lines.get(i)[1];
      Txn t;
      try {
        t = gson.fromJson(json, Txn.class);
      } catch (JsonSyntaxException ex) {
        rejected++;
        log("ERROR", "ingest", "rejected record " + (i + 1) + " of batch settle-" + String.format("%03d", shard) + " from "
            + source + ": " + ex.getMessage());
        continue;
      }
      log("DEBUG", "ingest", "txn=" + t.txn + " src=" + source + " merchant=" + t.merchant
          + " status=\"" + field(json, "status") + "\"->" + t.status + " amount=" + t.amount.toPlainString() + " " + t.currency
          + " auth=" + field(json, "authorizedAt") + "->" + t.authorizedAt.toInstant()
          + " capt=" + field(json, "capturedAt") + "->" + t.capturedAt.toInstant());
      if (rnd.nextInt(180) == 0) {
        log("WARN", "merchant", "merchant " + t.merchant + " has no MCC on file; defaulting to 5999");
      }
      if (t.currency.equals("SEK") && rnd.nextInt(60) == 0) {
        log("WARN", "fx", "txn " + t.txn + ": converted with cached SEK rate (26 h old)");
      }
      if (rnd.nextInt(400) == 0) {
        log("WARN", "dedupe", "duplicate delivery of txn " + t.txn + " from " + source + " ignored (identical payload)");
      }
      boolean negative = t.amount.signum() < 0;
      boolean consistent = t.status != null
          && (negative == (t.status == Status.REFUNDED || t.status == Status.CHARGEBACK));
      if (!consistent) {
        quarantined++;
        log("WARN", "recon", "txn " + t.txn + " (" + source + ") moved to quarantine: status/amount mismatch (status="
            + t.status + ", amount=" + t.amount.toPlainString() + " " + t.currency + ")");
        continue;
      }
      long latency = t.capturedAt.getTime() - t.authorizedAt.getTime();
      if (latency < 0) {
        badTimestamps++;
        log("ERROR", "validate", "txn " + t.txn + " (" + source + "): captured at " + t.capturedAt.toInstant()
            + " before authorization at " + t.authorizedAt.toInstant() + " (" + latency + " ms)");
        continue;
      }
      switch (t.status) {
        case SETTLED:
          settled++;
          break;
        case REFUNDED:
          refunded++;
          break;
        case CHARGEBACK:
          chargebacks++;
          break;
        default:
          pending++;
      }
      if (t.status != Status.PENDING && t.currency.equals("EUR")) {
        net = net.add(t.amount);
      }
      if (i % 1000 == 999) {
        log("INFO", "gc", "heap 388M/1024M after young collection (pause 5 ms)");
      }
    }
    log("INFO", "recon", "ingested " + lines.size() + " records from " + SOURCES.length + " feeds in " + shard + " batches");
    log("INFO", "recon", "summary: settled=" + settled + " refunded=" + refunded + " chargebacks=" + chargebacks
        + " pending=" + pending + " quarantined: " + quarantined + " rejected: " + rejected
        + " net EUR " + net.toPlainString());
    if (rejected > 0 || badTimestamps > 0) {
      if (badTimestamps > 0) {
        log("ERROR", "settle", badTimestamps + " transactions failed timestamp validation (capture before authorization)");
      }
      log("ERROR", "settle", rejected + " records could not be parsed; settlement file NOT generated");
      log("ERROR", "job", "nightly settlement reconciliation failed: unparseable records");
    } else if (quarantined > 0) {
      log("WARN", "settle", "settlement file generated without " + quarantined + " quarantined transactions");
      log("INFO", "job", "nightly settlement reconciliation finished with quarantined records");
    } else {
      log("INFO", "settle", "settlement file generated");
      log("INFO", "job", "nightly settlement reconciliation finished");
    }
  }
}
