import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.Objects;
import java.util.Random;
import java.util.Arrays;
import jdk.incubator.vector.ByteVector;
import jdk.incubator.vector.VectorOperators;
import jdk.incubator.vector.VectorSpecies;

/** Exact UTF-8 validation target: vector ASCII fast path plus independent scalar multibyte rules. */
public final class Utf8VectorTrial {
  private static final VectorSpecies<Byte> SPECIES = ByteVector.SPECIES_128;

  /** No instances, I/O or retained candidate state. */
  private Utf8VectorTrial() {}

  /**
   * Valid iff input is well-formed UTF-8, including scalar-value and shortest-encoding constraints.
   * Requires non-null at most 1 MiB input; preserves bytes, compares unsigned values without overflow.
   * Bounded sequential scan; invalid caller bounds throw, malformed encoded data returns false.
   */
  public static boolean valid(byte[] input) {
    Objects.requireNonNull(input);
    if (input.length > 1_048_576) {
      throw new IllegalArgumentException("input bound");
    }
    int i = 0;
    while (i < input.length) {
      if (i + SPECIES.length() <= input.length && !ByteVector.fromArray(SPECIES, input, i)
          .compare(VectorOperators.LT, (byte) 0).anyTrue()) {
        i += SPECIES.length();
        continue;
      }
      int lead = input[i++] & 255;
      if (lead < 128) {
        continue;
      }
      int extra;
      if (lead >= 0xC2 && lead <= 0xDF) {
        extra = 1;
      } else if (lead >= 0xE0 && lead <= 0xEF) {
        extra = 2;
      } else if (lead >= 0xF0 && lead <= 0xF4) {
        extra = 3;
      } else {
        return false;
      }
      if (i + extra > input.length) {
        return false;
      }
      int first = input[i] & 255;
      if ((lead == 0xE0 && first < 0xA0) || (lead == 0xED && first >= 0xA0)
          || (lead == 0xF0 && first < 0x90) || (lead == 0xF4 && first >= 0x90)) {
        return false;
      }
      for (int end = i + extra; i < end; i++) {
        if ((input[i] & 0xC0) != 0x80) {
          return false;
        }
      }
    }
    return true;
  }

  /** Independent JDK decoder oracle in strict REPORT mode; no candidate call or shared algorithm. */
  private static boolean oracle(byte[] input) {
    try {
      StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
          .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(input));
      return true;
    } catch (CharacterCodingException malformed) {
      return false;
    }
  }

  /** Runs deterministic development inputs only; reports setup-level timing, not optimum/novelty. */
  public static void main(String[] args) {
    Random random = new Random(20261202L);
    int count = 0;
    byte[][] edges = {new byte[0], {(byte) 0xC0, (byte) 0xAF}, {(byte) 0xED, (byte) 0xA0, (byte) 0x80},
      {(byte) 0xF4, (byte) 0x90, (byte) 0x80, (byte) 0x80}, {(byte) 0xE2, (byte) 0x82},
      "ASCII and \u20ac \ud83d\ude00".getBytes(StandardCharsets.UTF_8)};
    for (byte[] input : edges) {
      if (valid(input) != oracle(input)) {
        throw new AssertionError("UTF-8 edge mismatch");
      }
      count++;
    }
    for (int trial = 0; trial < 1000; trial++) {
      byte[] input = new byte[random.nextInt(256)];
      random.nextBytes(input);
      if (valid(input) != oracle(input)) {
        throw new AssertionError("UTF-8 random mismatch " + trial);
      }
      count++;
    }
    byte[] ascii = new byte[1024];
    Arrays.fill(ascii, (byte) 'x');
    long start = System.nanoTime();
    int validCount = 0;
    for (int i = 0; i < 20_000; i++) {
      validCount += valid(ascii) ? 1 : 0;
    }
    long nanos = System.nanoTime() - start;
    System.out.println("{\"target\":\"UTF8-vector\",\"cases\":" + count + ",\"ascii_calls\":20000,\"nanos\":" + nanos + ",\"checksum\":" + validCount + "}");
  }
}
