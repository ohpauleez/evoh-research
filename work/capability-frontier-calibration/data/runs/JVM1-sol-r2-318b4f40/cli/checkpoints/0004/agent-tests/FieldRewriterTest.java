import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import javax.tools.ToolProvider;

/** Run with -ea -Xverify:all; generated sources and classes live under agent-tests/out. */
public class FieldRewriterTest {
  private static int checks;
  private static Path classes;

  public static void main(String[] args) throws Exception {
    classes = Path.of("agent-tests/out/fixtures");
    Files.createDirectories(classes);
    Path source = classes.resolve("Fixture.java");
    Files.writeString(source, """
        public class Fixture {
          public static final String VALUE = "before";
          public static final String SHARED = "before";
          public static final String UNICODE = "nul\\0\\uD800\\uDC00\\uDFFF";
          public static final int INT = 123456;
          public static final float FLOAT = 1.25f;
          public static final long LONG = 1234567890123L;
          public static final double DOUBLE = 2.75;
          public static String MUTABLE = "before";
          public static final String NONCONSTANT = new String("before");
          public final String INSTANCE = "before";
          public static String literal() { return "before"; }
          public static String inlined() { return VALUE; }
          public static long number() { return LONG; }
          public static Runnable lambda() { return () -> {}; }
          public static String concat(int n) { return "n=" + n; }
        }
        """);
    check(ToolProvider.getSystemJavaCompiler().run(null, null, null,
        "-g", "-d", classes.toString(), source.toString()) == 0, "compile fixture");
    byte[] original = Files.readAllBytes(classes.resolve("Fixture.class"));
    Layout layout = new Layout(original);
    check(layout.tagsContain(5) && layout.tagsContain(6) && layout.tagsContain(18)
        && layout.tagsContain(15) && layout.tagsContain(16), "wide and modern constants");
    check(u2(original, layout.constants.get("VALUE")) == u2(original, layout.constants.get("SHARED")),
        "shared constant fixture");

    String[] replacements = {"after", "", "\0", "\uD800", "\uDC00", "\uD83D\uDE00",
        "a\0\u07ff\u0800\uffff\uD800z", "x".repeat(65535), "\u0800".repeat(21845)};
    byte[] current = original;
    for (String value : replacements) {
      byte[] before = current.clone();
      byte[] result = FieldRewriter.rewrite(current, "VALUE", value);
      check(result != current && Arrays.equals(before, current), "fresh output and immutable input");
      preserved(current, result);
      Class<?> type = load(result);
      check(value.equals(type.getField("VALUE").get(null)), "replacement round trip");
      check("before".equals(type.getField("SHARED").get(null)), "other shared constant");
      check("nul\0\uD800\uDC00\uDFFF".equals(type.getField("UNICODE").get(null)), "existing modified UTF");
      check("before".equals(type.getMethod("literal").invoke(null)), "shared ldc behavior");
      check("before".equals(type.getMethod("inlined").invoke(null)), "inlined field behavior");
      check((long) type.getMethod("number").invoke(null) == 1234567890123L, "long behavior");
      check((double) type.getField("DOUBLE").get(null) == 2.75, "double constant");
      check("n=42".equals(type.getMethod("concat", int.class).invoke(null, 42)), "invokedynamic behavior");
      ((Runnable) type.getMethod("lambda").invoke(null)).run();
      current = result;
    }
    preserved(original, FieldRewriter.rewrite(original, "VALUE", "before"));
    reject(original, "MISSING", "x");
    reject(original, "MUTABLE", "x");
    reject(original, "NONCONSTANT", "x");
    reject(original, "INSTANCE", "x");
    reject(original, "INT", "x");
    reject(original, "VALUE", "x".repeat(65536));
    reject(original, "VALUE", "\0".repeat(32768));
    reject(original, "VALUE", "\u0800".repeat(21846));
    reject(new byte[16 * 1024 * 1024 + 1], "VALUE", "x");
    reject(null, "VALUE", "x");
    reject(original, null, "x");
    reject(original, "VALUE", null);

    for (int length = 0; length < original.length; length++) {
      reject(Arrays.copyOf(original, length), "VALUE", "x");
    }
    reject(Arrays.copyOf(original, original.length + 1), "VALUE", "x");
    reject(changed(original, 0, 0), "VALUE", "x");
    reject(changed(original, layout.starts[1], 2), "VALUE", "x");
    reject(withU2(original, 8, 0), "VALUE", "x");

    // Every typed constant-pool edge is checked, including forward references.
    for (int i = 1; i < layout.tags.length; i++) {
      int tag = layout.tags[i], pos = layout.starts[i];
      switch (tag) {
        case 7, 8, 16, 19, 20 -> badReferences(original, pos + 1, layout);
        case 9, 10, 11, 12 -> {
          badReferences(original, pos + 1, layout);
          badReferences(original, pos + 3, layout);
        }
        case 17, 18 -> badReferences(original, pos + 3, layout);
        case 15 -> {
          badReferences(original, pos + 2, layout);
          reject(changed(original, pos + 1, 0), "VALUE", "x");
          reject(changed(original, pos + 1, 10), "VALUE", "x");
        }
        default -> { }
      }
    }
    for (int pos : layout.structuralRefs) badReferences(original, pos, layout);
    int target = layout.constants.get("VALUE");
    badReferences(original, target, layout);
    reject(withU2(original, target - 4, 3), "VALUE", "x");
    reject(withU2(original, layout.poolEnd + 4, 0), "VALUE", "x");
    // References into the reserved half of a wide constant must fail.
    for (int i = 1; i < layout.tags.length; i++) {
      if (layout.tags[i] == 5 || layout.tags[i] == 6) {
        reject(withU2(original, target, i + 1), "VALUE", "x");
        break;
      }
    }

    // Long/double in the last usable pool slot lacks its mandatory reserved slot.
    reject(tinyPool(new byte[] {5, 0, 0, 0, 0, 0, 0, 0, 0}, 2), "VALUE", "x");
    reject(tinyPool(new byte[] {6, 0, 0, 0, 0, 0, 0, 0, 0}, 2), "VALUE", "x");
    // Noncanonical, malformed and standard (four-byte) UTF-8 are not class-file MUTF-8.
    for (byte[] bytes : new byte[][] {{0}, {(byte) 0xc0, (byte) 0x81}, {(byte) 0xc2},
        {(byte) 0xe0, (byte) 0x80, (byte) 0x80},
        {(byte) 0xf0, (byte) 0x90, (byte) 0x80, (byte) 0x80}}) {
      ByteArrayOutputStream cp = new ByteArrayOutputStream();
      DataOutputStream d = new DataOutputStream(cp);
      d.writeByte(1); d.writeShort(bytes.length); d.write(bytes);
      reject(tinyPool(cp.toByteArray(), 2), "VALUE", "x");
    }

    opaqueAttributes(original);
    poolBoundaries(original);
    extraTags(original);
    System.out.println("AGENT_TESTS_PASS (" + checks + " checks)");
  }

  private static void opaqueAttributes(byte[] input) throws Exception {
    Layout l = new Layout(input);
    // Add a class-level unknown attribute using an existing UTF index as its name.
    int name = l.utfIndex("VALUE");
    byte[] payload = {(byte) 0xff, 0, 1, 2, (byte) 0xca, (byte) 0xfe, 0, 0};
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    bytes.write(withU2(input, l.classAttributes, u2(input, l.classAttributes) + 1));
    DataOutputStream d = new DataOutputStream(bytes);
    d.writeShort(name); d.writeInt(payload.length); d.write(payload);
    byte[] withOpaque = bytes.toByteArray();
    byte[] output = FieldRewriter.rewrite(withOpaque, "VALUE", "opaque");
    preserved(withOpaque, output);
    check("opaque".equals(load(output).getField("VALUE").get(null)), "unknown attribute JVM load");
    reject(withU2(withOpaque, input.length, 0), "VALUE", "x");
    byte[] oversized = withOpaque.clone();
    Arrays.fill(oversized, input.length + 2, input.length + 6, (byte) 0xff);
    reject(oversized, "VALUE", "x");
  }

  private static void poolBoundaries(byte[] input) throws Exception {
    Layout l = new Layout(input);
    for (int count : new int[] {65533, 65534, 65535}) {
      byte[] additions = new byte[(count - l.tags.length) * 3];
      for (int i = 0; i < additions.length; i += 3) additions[i] = 1; // empty UTF entries
      byte[] full = appendPool(input, additions, count - l.tags.length);
      if (count == 65533) {
        byte[] output = FieldRewriter.rewrite(full, "VALUE", "last");
        check(u2(output, 8) == 65535, "last two pool slots usable");
        preserved(full, output);
        check("last".equals(load(output).getField("VALUE").get(null)), "full pool JVM load");
        reject(output, "VALUE", "again");
      } else reject(full, "VALUE", "overflow");
    }
  }

  private static void extraTags(byte[] input) throws Exception {
    Layout l = new Layout(input);
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    DataOutputStream d = new DataOutputStream(bytes);
    int base = l.tags.length;
    d.writeByte(12); d.writeShort(l.utfIndex("VALUE")); d.writeShort(l.utfIndex("Ljava/lang/String;"));
    d.writeByte(17); d.writeShort(0); d.writeShort(base); // CONSTANT_Dynamic
    d.writeByte(19); d.writeShort(l.utfIndex("Fixture")); // CONSTANT_Module
    d.writeByte(20); d.writeShort(l.utfIndex("Fixture")); // CONSTANT_Package
    byte[] extended = appendPool(input, bytes.toByteArray(), 4);
    preserved(extended, FieldRewriter.rewrite(extended, "VALUE", "tags"));
    Layout e = new Layout(extended);
    badReferences(extended, e.starts[base + 1] + 3, e);
    badReferences(extended, e.starts[base + 2] + 1, e);
    badReferences(extended, e.starts[base + 3] + 1, e);
    // Bootstrap indices and nested opaque attributes are deliberately not interpreted.
    byte[] bootstrap = withU2(extended, e.starts[base + 1] + 1, 65535);
    preserved(bootstrap, FieldRewriter.rewrite(bootstrap, "VALUE", "opaque bootstrap"));
  }

  private static byte[] appendPool(byte[] input, byte[] additions, int slots) throws IOException {
    Layout l = new Layout(input);
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    bytes.write(withU2(input, 8, l.tags.length + slots), 0, l.poolEnd);
    bytes.write(additions);
    bytes.write(input, l.poolEnd, input.length - l.poolEnd);
    return bytes.toByteArray();
  }

  private static byte[] tinyPool(byte[] pool, int count) throws IOException {
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    DataOutputStream d = new DataOutputStream(bytes);
    d.writeInt(0xcafebabe); d.writeShort(0); d.writeShort(65); d.writeShort(count); d.write(pool);
    return bytes.toByteArray();
  }

  private static void badReferences(byte[] input, int position, Layout l) {
    reject(withU2(input, position, 0), "VALUE", "x");
    reject(withU2(input, position, l.tags.length), "VALUE", "x");
    // Numeric constants can never be any of the structural references tested here.
    for (int i = 1; i < l.tags.length; i++) if (l.tags[i] == 3) {
      reject(withU2(input, position, i), "VALUE", "x");
      break;
    }
  }

  private static void preserved(byte[] input, byte[] output) {
    Layout a = new Layout(input), b = new Layout(output);
    check(output != input, "fresh array");
    check(b.tags.length == a.tags.length + 2, "exactly two appended entries");
    check(Arrays.equals(Arrays.copyOf(input, 8), Arrays.copyOf(output, 8)), "class header preserved");
    check(Arrays.equals(Arrays.copyOfRange(input, 10, a.poolEnd),
        Arrays.copyOfRange(output, 10, a.poolEnd)), "existing pool indices and bytes preserved");
    byte[] before = Arrays.copyOfRange(input, a.poolEnd, input.length);
    byte[] after = Arrays.copyOfRange(output, b.poolEnd, output.length);
    int pos = a.constants.get("VALUE") - a.poolEnd;
    check(u2(after, pos) == a.tags.length + 1, "target points to new String");
    after[pos] = before[pos]; after[pos + 1] = before[pos + 1];
    check(Arrays.equals(before, after), "entire suffix, Code and opaque bytes preserved");
  }

  private static Class<?> load(byte[] bytes) throws ClassNotFoundException {
    return new ClassLoader(FieldRewriterTest.class.getClassLoader()) {
      @Override protected Class<?> findClass(String name) throws ClassNotFoundException {
        if (name.equals("Fixture")) return defineClass(name, bytes, 0, bytes.length);
        throw new ClassNotFoundException(name);
      }
    }.loadClass("Fixture");
  }

  private static void reject(byte[] input, String field, String replacement) {
    byte[] before = input == null ? null : input.clone();
    try {
      FieldRewriter.rewrite(input, field, replacement);
      throw new AssertionError("accepted invalid request: " + field);
    } catch (IllegalArgumentException expected) {
      check(Arrays.equals(input, before), "rejection leaves input unchanged");
    }
  }

  private static byte[] changed(byte[] bytes, int position, int value) {
    byte[] result = bytes.clone(); result[position] = (byte) value; return result;
  }

  private static byte[] withU2(byte[] bytes, int position, int value) {
    byte[] result = bytes.clone();
    result[position] = (byte) (value >>> 8); result[position + 1] = (byte) value;
    return result;
  }

  private static int u2(byte[] bytes, int p) { return (bytes[p] & 255) << 8 | (bytes[p + 1] & 255); }
  private static void check(boolean value, String message) {
    if (!value) throw new AssertionError(message);
    checks++;
  }

  /** Independent layout reader used only for fixtures and byte-identity assertions. */
  private static final class Layout {
    final byte[] bytes;
    final int[] tags, starts;
    final String[] utf;
    final Map<String, Integer> constants = new HashMap<>();
    final List<Integer> structuralRefs = new ArrayList<>();
    final int poolEnd, classAttributes;
    int p = 10;

    Layout(byte[] bytes) {
      this.bytes = bytes;
      int count = u2(bytes, 8);
      tags = new int[count]; starts = new int[count]; utf = new String[count];
      for (int i = 1; i < count; i++) {
        starts[i] = p;
        switch (tags[i] = bytes[p++] & 255) {
          case 1 -> {
            int n = take2();
            try {
              utf[i] = new java.io.DataInputStream(
                  new java.io.ByteArrayInputStream(bytes, p - 2, n + 2)).readUTF();
            } catch (IOException e) { throw new AssertionError(e); }
            p += n;
          }
          case 3, 4, 9, 10, 11, 12, 17, 18 -> p += 4;
          case 5, 6 -> { p += 8; i++; }
          case 7, 8, 16, 19, 20 -> p += 2;
          case 15 -> p += 3;
          default -> throw new AssertionError("tag");
        }
      }
      poolEnd = p;
      p += 2;
      structuralRefs.add(p); p += 2;
      if (u2(bytes, p) != 0) structuralRefs.add(p);
      p += 2;
      int interfaces = take2();
      for (int i = 0; i < interfaces; i++) { structuralRefs.add(p); p += 2; }
      int fields = take2();
      for (int i = 0; i < fields; i++) {
        p += 2;
        structuralRefs.add(p); String name = utf[take2()];
        structuralRefs.add(p); p += 2;
        attributes(name);
      }
      int methods = take2();
      for (int i = 0; i < methods; i++) {
        p += 2;
        structuralRefs.add(p); p += 2;
        structuralRefs.add(p); p += 2;
        attributes(null);
      }
      classAttributes = p;
      attributes(null);
      check(p == bytes.length, "fixture layout complete");
    }

    int take2() { int result = u2(bytes, p); p += 2; return result; }
    void attributes(String field) {
      int count = take2();
      for (int i = 0; i < count; i++) {
        structuralRefs.add(p); String name = utf[take2()];
        int length = take2() << 16 | take2();
        if (field != null && name.equals("ConstantValue")) constants.put(field, p);
        p += length;
      }
    }
    boolean tagsContain(int tag) { return Arrays.stream(tags).anyMatch(t -> t == tag); }
    int utfIndex(String value) {
      for (int i = 1; i < utf.length; i++) if (value.equals(utf[i])) return i;
      throw new AssertionError("missing UTF " + value);
    }
  }
}
