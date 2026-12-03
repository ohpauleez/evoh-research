import java.io.*;
import java.nio.file.*;
import java.util.*;
import javax.tools.ToolProvider;

/** Run with assertions and -Xverify:all; no dependencies beyond JDK 21. */
public class FieldRewriterTest {
  interface Action { void run() throws Exception; }
  static int checks;
  static void check(boolean value) {
    checks++;
    if (!value) throw new AssertionError("check " + checks);
  }
  static void reject(Action action) throws Exception {
    try { action.run(); } catch (IllegalArgumentException expected) { checks++; return; }
    throw new AssertionError("expected IllegalArgumentException");
  }
  static int u2(byte[] b, int p) { return (b[p] & 255) * 256 + (b[p + 1] & 255); }
  static void put2(byte[] b, int p, int n) { b[p] = (byte)(n >>> 8); b[p + 1] = (byte)n; }
  static byte[] changed(byte[] b, int p, int n) {
    byte[] copy = b.clone(); put2(copy, p, n); return copy;
  }
  static class Pool {
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    DataOutputStream d = new DataOutputStream(bytes);
    int count = 1;
    int utf(String s) throws IOException { int i = count++; d.writeByte(1); d.writeUTF(s); return i; }
    int entry(int tag, int... refs) throws IOException {
      int i = count++;
      d.writeByte(tag);
      switch (tag) {
        case 3, 4 -> d.writeInt(42);
        case 5, 6 -> { d.writeLong(42); count++; }
        case 15 -> { d.writeByte(refs[0]); d.writeShort(refs[1]); }
        default -> { for (int ref : refs) d.writeShort(ref); }
      }
      return i;
    }
  }
  static void attribute(DataOutputStream d, int name, byte[] payload) throws IOException {
    d.writeShort(name); d.writeInt(payload.length); d.write(payload);
  }
  static final byte[] OPAQUE = {0, -1, 0, 3, 17, -128, 9};
  static void field(DataOutputStream d, int flags, int name, int descriptor,
                    int cvName, int constant, int opaque) throws IOException {
    d.writeShort(flags); d.writeShort(name); d.writeShort(descriptor);
    d.writeShort(constant == 0 ? 1 : 2);
    if (constant != 0) attribute(d, cvName, new byte[]{(byte)(constant >>> 8), (byte)constant});
    attribute(d, opaque, OPAQUE);
  }
  static byte[] fixture(String initial, int poolCount, boolean exotic) throws IOException {
    Pool p = new Pool();
    int className = p.utf("Probe"), self = p.entry(7, className);
    int objectName = p.utf("java/lang/Object"), parent = p.entry(7, objectName);
    int value = p.utf("VALUE"), string = p.utf("Ljava/lang/String;"), cv = p.utf("ConstantValue");
    int text = p.utf(initial), constant = p.entry(8, text), other = p.utf("OTHER");
    int method = p.utf("text"), signature = p.utf("()Ljava/lang/String;"), codeName = p.utf("Code");
    int wide = p.entry(5), decimal = p.entry(6), integer = p.entry(3), floating = p.entry(4);
    int opaque = p.utf("Opaque"), number = p.utf("NUMBER"), intType = p.utf("I");
    int longName = p.utf("WIDE"), longType = p.utf("J"), doubleName = p.utf("DECIMAL");
    int doubleType = p.utf("D"), floatName = p.utf("FLOAT"), floatType = p.utf("F");
    int plain = p.utf("PLAIN"), mutable = p.utf("MUTABLE");
    int serializableName = p.utf("java/io/Serializable"), serializable = p.entry(7, serializableName);
    if (exotic) {
      int nat = p.entry(12, method, signature);
      int fieldNat = p.entry(12, value, string);
      int fr = p.entry(9, self, fieldNat), mr = p.entry(10, self, nat), imr = p.entry(11, self, nat);
      p.entry(16, signature);
      p.entry(17, 65535, fieldNat); // Bootstrap indices deliberately remain opaque.
      p.entry(18, 65535, nat);
      for (int k = 1; k <= 9; k++) p.entry(15, k, k <= 4 ? fr : k == 9 ? imr : mr);
      p.entry(15, 6, imr); p.entry(15, 7, imr);
      p.entry(19, className); p.entry(20, className);
    }
    while (p.count < poolCount) p.entry(3);
    ByteArrayOutputStream out = new ByteArrayOutputStream();
    DataOutputStream d = new DataOutputStream(out);
    d.writeInt(0xcafebabe); d.writeShort(0); d.writeShort(65); d.writeShort(p.count);
    p.bytes.writeTo(out);
    d.writeShort(0x21); d.writeShort(self); d.writeShort(parent); d.writeShort(1); d.writeShort(serializable);
    d.writeShort(8);
    field(d, 0x19, value, string, cv, constant, opaque);
    field(d, 0x19, other, string, cv, constant, opaque);
    field(d, 0x19, number, intType, cv, integer, opaque);
    field(d, 0x19, longName, longType, cv, wide, opaque);
    field(d, 0x19, doubleName, doubleType, cv, decimal, opaque);
    field(d, 0x19, floatName, floatType, cv, floating, opaque);
    field(d, 0x19, plain, string, cv, 0, opaque);
    field(d, 0x09, mutable, string, cv, constant, opaque);
    d.writeShort(1); d.writeShort(0x09); d.writeShort(method); d.writeShort(signature); d.writeShort(2);
    ByteArrayOutputStream code = new ByteArrayOutputStream(); DataOutputStream c = new DataOutputStream(code);
    c.writeShort(1); c.writeShort(0); c.writeInt(3);
    c.writeByte(0x12); c.writeByte(constant); c.writeByte(0xb0); c.writeShort(0); c.writeShort(0);
    attribute(d, codeName, code.toByteArray()); attribute(d, opaque, OPAQUE);
    d.writeShort(1); attribute(d, opaque, OPAQUE);
    return out.toByteArray();
  }
  static class Layout {
    byte[] b; int pos = 10, poolEnd, target;
    int[] tags, offsets;
    String[] strings;
    List<Integer> structural = new ArrayList<>(), lengths = new ArrayList<>();
    Map<String, Integer> constants = new HashMap<>();
    Map<String, Integer> memberNames = new HashMap<>();
    int read2() { int v = u2(b, pos); pos += 2; return v; }
    void reference() { structural.add(pos); pos += 2; }
    Layout(byte[] b) throws IOException {
      this.b = b; int count = u2(b, 8);
      tags = new int[count]; offsets = new int[count]; strings = new String[count];
      for (int i = 1; i < count; i++) {
        offsets[i] = pos; int tag = tags[i] = b[pos++] & 255;
        switch (tag) {
          case 1 -> { int size = u2(b, pos); strings[i] = new DataInputStream(new ByteArrayInputStream(b, pos, size + 2)).readUTF(); pos += size + 2; }
          case 3, 4 -> pos += 4;
          case 5, 6 -> { pos += 8; i++; }
          case 7, 8, 16, 19, 20 -> reference();
          case 9, 10, 11, 12 -> { reference(); reference(); }
          case 17, 18 -> { pos += 2; reference(); }
          case 15 -> { pos++; reference(); }
          default -> throw new AssertionError(tag);
        }
      }
      poolEnd = pos; pos += 2; reference(); reference();
      int interfaces = read2(); for (int i = 0; i < interfaces; i++) reference();
      members(true); members(false); attributes(null);
      check(pos == b.length);
    }
    void members(boolean fields) {
      int count = read2();
      for (int i = 0; i < count; i++) {
        pos += 2; String name = strings[u2(b, pos)];
        if (fields) memberNames.put(name, pos);
        reference(); reference();
        attributes(fields ? name : null);
      }
    }
    void attributes(String field) {
      int count = read2();
      for (int i = 0; i < count; i++) {
        String name = strings[u2(b, pos)]; reference(); lengths.add(pos);
        int length = (u2(b, pos) << 16) | u2(b, pos + 2); pos += 4;
        if (field != null && name.equals("ConstantValue")) {
          constants.put(field, pos); structural.add(pos);
          if (field.equals("VALUE")) target = pos;
        }
        pos += length;
      }
    }
  }
  static Class<?> load(byte[] bytes) {
    return new ClassLoader() { Class<?> define() { return defineClass(null, bytes, 0, bytes.length); } }.define();
  }
  static byte[] rewrite(byte[] original, String replacement) throws Exception {
    byte[] snapshot = original.clone(); Layout before = new Layout(original);
    byte[] result = FieldRewriter.rewrite(original, "VALUE", replacement);
    check(result != original); check(Arrays.equals(original, snapshot));
    Layout after = new Layout(result);
    check(u2(result, 8) == u2(original, 8) + 2);
    check(Arrays.equals(Arrays.copyOfRange(original, 0, 8), Arrays.copyOfRange(result, 0, 8)));
    check(Arrays.equals(Arrays.copyOfRange(original, 10, before.poolEnd), Arrays.copyOfRange(result, 10, before.poolEnd)));
    byte[] oldSuffix = Arrays.copyOfRange(original, before.poolEnd, original.length);
    byte[] newSuffix = Arrays.copyOfRange(result, after.poolEnd, result.length);
    put2(newSuffix, before.target - before.poolEnd, u2(oldSuffix, before.target - before.poolEnd));
    check(Arrays.equals(oldSuffix, newSuffix)); // Includes all Code and opaque attribute bytes.
    return result;
  }
  static void malformed(byte[] bytes) throws Exception {
    byte[] copy = bytes.clone();
    reject(() -> FieldRewriter.rewrite(bytes, "VALUE", "after"));
    check(Arrays.equals(bytes, copy));
  }
  public static void main(String[] args) throws Exception {
    String initial = "old\u0000\u00e9\ud83d\ude80\ud800\udfff";
    byte[] original = fixture(initial, 0, false);
    String[] replacements = {"after", "", "\u0000", "\u00e9\u4e2d\ud83d\ude80", "\ud800x\udfff",
        "x".repeat(65535), "\u0000".repeat(32767) + "x", "\ud800".repeat(21845)};
    byte[] current = original;
    for (String replacement : replacements) {
      current = rewrite(current, replacement);
      Class<?> c = load(current);
      check(c.getName().equals("Probe"));
      check(c.getField("VALUE").get(null).equals(replacement));
      check(c.getField("OTHER").get(null).equals(initial));
      check(c.getMethod("text").invoke(null).equals(initial));
      check(c.getField("NUMBER").getInt(null) == 42);
      check(c.getField("WIDE").getLong(null) == 42L);
      check(Double.doubleToRawLongBits(c.getField("DECIMAL").getDouble(null)) == 42L);
      check(Float.floatToRawIntBits(c.getField("FLOAT").getFloat(null)) == 42);
    }
    for (String s : new String[]{"x".repeat(65536), "\u0000".repeat(32768), "\ud800".repeat(21846)})
      reject(() -> FieldRewriter.rewrite(original, "VALUE", s));
    for (String name : new String[]{"missing", "PLAIN", "MUTABLE", "NUMBER"})
      reject(() -> FieldRewriter.rewrite(original, name, "x"));
    reject(() -> FieldRewriter.rewrite(null, "VALUE", "x"));
    reject(() -> FieldRewriter.rewrite(original, null, "x"));
    reject(() -> FieldRewriter.rewrite(original, "VALUE", null));
    malformed(new byte[16 * 1024 * 1024 + 1]);
    for (int i = 0; i < original.length; i++) malformed(Arrays.copyOf(original, i));
    malformed(Arrays.copyOf(original, original.length + 1));
    byte[] bad = original.clone(); bad[0] = 0; malformed(bad);
    malformed(changed(original, 8, 0));
    Layout l = new Layout(original);
    malformed(changed(original, l.memberNames.get("OTHER"), u2(original, l.memberNames.get("VALUE"))));
    malformed(changed(original, l.memberNames.get("VALUE") - 2, 0x11)); // final, not static
    malformed(changed(original, l.memberNames.get("VALUE") - 2, 0x09)); // static, not final
    for (int index : l.structural) {
      malformed(changed(original, index, 0));
      malformed(changed(original, index, u2(original, 8)));
    }
    for (int index : l.lengths) { bad = original.clone(); Arrays.fill(bad, index, index + 4, (byte)255); malformed(bad); }
    malformed(changed(original, l.constants.get("OTHER"), 1));
    malformed(changed(original, l.constants.get("NUMBER"), u2(original, l.target)));
    for (int tag : new int[]{0, 2, 13, 14, 21, 255}) {
      bad = original.clone(); bad[10] = (byte)tag; malformed(bad);
    }
    for (int i = 1; i < l.tags.length; i++) {
      if (l.tags[i] == 5 || l.tags[i] == 6) {
        malformed(changed(original, 8, i + 1));
        malformed(changed(original, l.target, i + 1));
      }
    }
    // Noncanonical and truncated modified UTF encodings must not be silently normalized.
    for (int[] encoding : new int[][]{{0, 65}, {0xc1, 0x81}, {0xc0, 0x81}, {0xf0, 0x80}, {0x80, 0x80}}) {
      bad = original.clone(); bad[13] = (byte)encoding[0]; bad[14] = (byte)encoding[1]; malformed(bad);
    }
    byte[] exotic = fixture("before", 0, true);
    rewrite(exotic, "after");
    Layout e = new Layout(exotic);
    for (int index : e.structural) malformed(changed(exotic, index, 0));
    for (int i = 1; i < e.tags.length; i++) if (e.tags[i] == 15) {
      for (int kind : new int[]{0, 10, 255}) {
        bad = exotic.clone(); bad[e.offsets[i] + 1] = (byte)kind; malformed(bad);
      }
      malformed(changed(exotic, e.offsets[i] + 2, 1));
    }
    byte[] nearFull = fixture("before", 65533, false);
    byte[] full = rewrite(nearFull, "last"); check(u2(full, 8) == 65535);
    check(load(full).getField("VALUE").get(null).equals("last"));
    malformed(full); malformed(fixture("before", 65534, false));
    sizeBoundary(original, l);
    compilerFixture();
    System.out.println("AGENT_TESTS_PASS (" + checks + " checks)");
  }
  static void sizeBoundary(byte[] original, Layout layout) throws Exception {
    // Grow only the final unknown class attribute to the exact input-size limit.
    byte[] atLimit = Arrays.copyOf(original, 16 * 1024 * 1024);
    int lengthOffset = layout.lengths.getLast();
    int length = atLimit.length - lengthOffset - 4;
    put2(atLimit, lengthOffset, length >>> 16); put2(atLimit, lengthOffset + 2, length);
    byte[] result = FieldRewriter.rewrite(atLimit, "VALUE", "at limit");
    check(result.length > atLimit.length);
    check(load(result).getField("VALUE").get(null).equals("at limit"));
    // The limit applies to each input, even when it came from an earlier rewrite.
    reject(() -> FieldRewriter.rewrite(result, "VALUE", "again"));
  }
  static void compilerFixture() throws Exception {
    Path dir = Path.of("agent-tests/out/compiler"); Files.createDirectories(dir);
    Path source = dir.resolve("Modern.java");
    Files.writeString(source, """
        public class Modern {
          public static final String VALUE = "before\\0é🚀";
          public static final String OTHER = VALUE;
          public static final long LONG = 1234567890123L;
          public static final double DOUBLE = 2.5;
          public static String text() { return VALUE; }
          public static String concat(int n) { return "n=" + n; }
          public static Runnable lambda() { return () -> {}; }
          public static final String café = "untouched";
        }
        """);
    check(ToolProvider.getSystemJavaCompiler().run(null, null, null, "--release", "21", "-g", "-d", dir.toString(), source.toString()) == 0);
    byte[] original = Files.readAllBytes(dir.resolve("Modern.class"));
    byte[] result = rewrite(original, "changed\u0000🚀"); Class<?> c = load(result);
    check(c.getField("VALUE").get(null).equals("changed\u0000🚀"));
    check(c.getField("OTHER").get(null).equals("before\u0000é🚀"));
    check(c.getMethod("text").invoke(null).equals("before\u0000é🚀"));
    check(c.getMethod("concat", int.class).invoke(null, 7).equals("n=7"));
    ((Runnable)c.getMethod("lambda").invoke(null)).run();
    byte[] unicode = FieldRewriter.rewrite(result, "café", "new");
    check(load(unicode).getField("café").get(null).equals("new"));
  }
}
