import com.google.gson.Strictness;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.MalformedJsonException;
import java.io.StringReader;

/** Real typed-API migration endpoint, with both strict and legacy compatibility behavior. */
public final class MigrationAfter {
  /** No instances. */
  private MigrationAfter() {}

  /** Current explicit STRICT rejects TRUE; LEGACY_STRICT retains the older observable behavior. */
  public static void main(String[] args) throws Exception {
    boolean rejected = false;
    try (JsonReader reader = new JsonReader(new StringReader("TRUE"))) {
      reader.setStrictness(Strictness.STRICT);
      try {
        reader.nextBoolean();
      } catch (MalformedJsonException expected) {
        rejected = true;
      }
    }
    if (!rejected) {
      throw new AssertionError("strict migration did not reject TRUE");
    }
    try (JsonReader reader = new JsonReader(new StringReader("TRUE"))) {
      reader.setStrictness(Strictness.LEGACY_STRICT);
      if (!reader.nextBoolean()) {
        throw new AssertionError("legacy compatibility lost");
      }
    }
    System.out.println("{\"new_api\":\"Strictness\",\"STRICT_rejects_TRUE\":true,\"legacy_compatible\":true}");
  }
}
