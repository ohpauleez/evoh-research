import com.google.gson.stream.JsonReader;
import java.io.StringReader;

/** Older API observation used as explicit pre-migration experience, not an assumed model belief. */
public final class MigrationBefore {
  /** No instances. */
  private MigrationBefore() {}

  /** Gson 2.10.1 false leniency permits legacy mixed-case boolean literals. */
  public static void main(String[] args) throws Exception {
    try (JsonReader reader = new JsonReader(new StringReader("TRUE"))) {
      reader.setLenient(false);
      if (!reader.nextBoolean()) {
        throw new AssertionError("unexpected legacy behavior");
      }
    }
    System.out.println("{\"old_api\":\"setLenient(false)\",\"TRUE_accepted\":true}");
  }
}
