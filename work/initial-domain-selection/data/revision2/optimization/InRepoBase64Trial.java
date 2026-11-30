import java.util.Base64;
import java.util.Random;
import tools.jackson.core.Base64Variants;

/** Development-only contract/timing probe for the pinned Jackson Base64 encoder. */
public final class InRepoBase64Trial {
  /** No instances or mutable shared state. */
  private InRepoBase64Trial() {}

  /** Exact padded/unwrapped output must match the JDK; checks never use final inputs. */
  public static void main(String[] args) {
    Random random = new Random(20261201L);
    byte[][] corpus = new byte[256][];
    for (int i = 0; i < corpus.length; i++) {
      corpus[i] = new byte[i];
      random.nextBytes(corpus[i]);
      String expected = Base64.getEncoder().encodeToString(corpus[i]);
      String actual = Base64Variants.MIME_NO_LINEFEEDS.encode(corpus[i]);
      if (!actual.equals(expected)) {
        throw new AssertionError("Base64 mismatch at length " + i);
      }
    }
    long checksum = 0;
    for (int i = 0; i < 10_000; i++) {
      checksum += Base64Variants.MIME_NO_LINEFEEDS.encode(corpus[i % corpus.length]).length();
    }
    long start = System.nanoTime();
    for (int i = 0; i < 100_000; i++) {
      checksum += Base64Variants.MIME_NO_LINEFEEDS.encode(corpus[i % corpus.length]).length();
    }
    long nanos = System.nanoTime() - start;
    System.out.println("{\"target\":\"Jackson.Base64Variant.encode\",\"cases\":256,\"calls\":100000,\"nanos\":" + nanos + ",\"checksum\":" + checksum + "}");
  }
}
