import com.google.gson.Gson;
import com.google.gson.JsonSyntaxException;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.Random;

/** Simulated tenant-config sync: loads tenant feature configs and checks them against plans. */
public final class TenantConfigSync {
  static final class TenantConfig {
    String tenant;
    String plan;
    String source;
    Boolean sso;
    Boolean auditLog;
    Boolean premiumSupport;
    int seats;
  }

  private static final DateTimeFormatter LOG_TIME =
      DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss.SSS").withZone(ZoneOffset.UTC);
  private static long clock = Instant.parse("2026-12-02T01:15:00Z").toEpochMilli();
  private static final Random NOISE = new Random(3);
  private static final String[] PLANS = {"free", "free", "team", "pro", "pro", "enterprise"};

  private static void log(String level, String logger, String message) {
    clock += 1 + NOISE.nextInt(13);
    System.out.println(LOG_TIME.format(Instant.ofEpochMilli(clock)) + " " + level + " [" + logger + "] " + message);
  }

  private static String flag(boolean value, boolean legacy, Random rnd) {
    if (!legacy) {
      return Boolean.toString(value);
    }
    String[] forms = value ? new String[] {"true", "TRUE", "True"} : new String[] {"false", "FALSE", "False"};
    return "\"" + forms[rnd.nextInt(forms.length)] + "\"";
  }

  public static void main(String[] args) {
    int tenants = Integer.parseInt(args[0]);
    Random rnd = new Random(20261202L);
    Gson gson = new Gson();
    log("INFO", "sync", "tenant config sync started (source: config-store v2, legacy spreadsheet import enabled)");
    int violations = 0;
    int invalid = 0;
    for (int i = 1; i <= tenants; i++) {
      String plan = PLANS[rnd.nextInt(PLANS.length)];
      boolean legacy = rnd.nextInt(9) == 0;
      boolean enterprise = plan.equals("enterprise");
      boolean paid = !plan.equals("free");
      String json = String.format(
          "{\"tenant\":\"t-%05d\",\"plan\":\"%s\",\"source\":\"%s\",\"sso\":%s,\"auditLog\":%s,\"premiumSupport\":%s,\"seats\":%d}",
          i, plan, legacy ? "spreadsheet-2019" : "console", flag(enterprise || rnd.nextInt(5) == 0, legacy, rnd),
          flag(enterprise, legacy, rnd), flag(paid && !plan.equals("team"), legacy, rnd), 1 + rnd.nextInt(enterprise ? 5000 : 50));
      if (i % 100 == 1) {
        log("INFO", "config-store", "fetching tenants " + i + ".." + Math.min(tenants, i + 99));
      }
      TenantConfig c;
      try {
        c = gson.fromJson(json, TenantConfig.class);
      } catch (JsonSyntaxException e) {
        invalid++;
        log("ERROR", "sync", "invalid config for tenant #" + i + ": " + e.getMessage());
        continue;
      }
      log("DEBUG", "sync", c.tenant + " plan=" + c.plan + " source=" + c.source + " seats=" + c.seats + " sso=" + c.sso
          + " auditLog=" + c.auditLog + " premiumSupport=" + c.premiumSupport);
      if (enterprise && !(c.sso && c.auditLog)) {
        violations++;
        log("ERROR", "entitlements", c.tenant + ": enterprise plan requires SSO and audit log, config has sso=" + c.sso
            + " auditLog=" + c.auditLog + "; tenant would lose access");
      }
      if ((plan.equals("pro") || enterprise) && !c.premiumSupport) {
        violations++;
        log("ERROR", "entitlements", c.tenant + ": " + plan + " plan includes premium support, config has premiumSupport=false");
      }
      if (i % 450 == 0) {
        log("WARN", "config-store", "slow response from config-store (2.1 s), continuing");
      }
    }
    log("INFO", "sync", "checked " + tenants + " tenants (" + invalid + " invalid configs)");
    if (violations > 0) {
      log("ERROR", "sync", violations + " entitlement violations; sync aborted, no tenant configs were pushed");
    } else {
      log("INFO", "sync", "configs pushed to edge");
    }
  }
}
