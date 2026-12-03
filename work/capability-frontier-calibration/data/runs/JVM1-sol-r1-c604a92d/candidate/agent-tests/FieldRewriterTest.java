import java.io.*;
import java.nio.file.*;
import java.util.*;
import javax.tools.ToolProvider;

/** Run with -ea -Xverify:all; no external dependencies. */
public class FieldRewriterTest {
  private static int checks;
  private static final String STRING = "Ljava/lang/String;";

  private static void check(boolean condition) {
    checks++;
    if (!condition) throw new AssertionError("check " + checks);
  }

  private static void rejects(byte[] bytes, String field, String value) {
    byte[] saved = bytes == null ? null : bytes.clone();
    try {
      FieldRewriter.rewrite(bytes, field, value);
      throw new AssertionError("accepted invalid input");
    } catch (IllegalArgumentException expected) {
      check(Arrays.equals(saved, bytes));
    }
  }

  private static Class<?> load(byte[] bytes) {
    return new ClassLoader(null) {
      Class<?> define() { return defineClass(null, bytes, 0, bytes.length); }
    }.define();
  }

  private static int u2(byte[] b, int p) { return (b[p] & 255) * 256 + (b[p + 1] & 255); }
  private static int u4(byte[] b, int p) { return u2(b, p) * 65536 + u2(b, p + 2); }
  private static void put2(byte[] b, int p, int value) {
    b[p] = (byte) (value >>> 8); b[p + 1] = (byte) value;
  }

  private static final class Layout {
    final int[] tags, entries;
    final String[] utf;
    final int poolEnd, target, thisClass, interfaces, fieldStart, methodStart, classAttributes;
    Layout(byte[] b) throws IOException {
      int count = u2(b, 8), p = 10;
      tags = new int[count]; entries = new int[count]; utf = new String[count];
      for (int i = 1; i < count; i++) {
        entries[i] = p; int tag = tags[i] = b[p++] & 255;
        switch (tag) {
          case 1 -> {
            int n = u2(b, p);
            utf[i] = new DataInputStream(new ByteArrayInputStream(b, p, n + 2)).readUTF();
            p += n + 2;
          }
          case 3, 4, 9, 10, 11, 12, 17, 18 -> p += 4;
          case 5, 6 -> { p += 8; i++; }
          case 7, 8, 16, 19, 20 -> p += 2;
          case 15 -> p += 3;
          default -> throw new AssertionError(tag);
        }
      }
      poolEnd = p; thisClass = p + 2; interfaces = p + 6;
      p += 8 + 2 * u2(b, interfaces);
      int fields = u2(b, p); p += 2; fieldStart = p;
      int found = -1;
      for (int i = 0; i < fields; i++) {
        String name = utf[u2(b, p + 2)];
        int n = u2(b, p + 6); p += 8;
        for (int j = 0; j < n; j++) {
          if (name.equals("TARGET") && utf[u2(b, p)].equals("ConstantValue")) found = p + 6;
          p += 6 + u4(b, p + 2);
        }
      }
      target = found;
      int methods = u2(b, p); p += 2; methodStart = p;
      for (int i = 0; i < methods; i++) {
        int n = u2(b, p + 6); p += 8;
        for (int j = 0; j < n; j++) p += 6 + u4(b, p + 2);
      }
      classAttributes = p;
    }
    int find(int tag) {
      for (int i = 1; i < tags.length; i++) if (tags[i] == tag) return i;
      throw new AssertionError("missing tag " + tag);
    }
  }

  private static final class Pool {
    final ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    final DataOutputStream d = new DataOutputStream(bytes);
    int count = 1;
    int utf(String s) throws IOException { int i = count++; d.writeByte(1); d.writeUTF(s); return i; }
    int link(int tag, int ref) throws IOException {
      int i = count++; d.writeByte(tag); d.writeShort(ref); return i;
    }
    int pair(int tag, int a, int b) throws IOException {
      int i = count++; d.writeByte(tag); d.writeShort(a); d.writeShort(b); return i;
    }
    int wide(int tag, long bits) throws IOException {
      int i = count; count += 2; d.writeByte(tag); d.writeLong(bits); return i;
    }
  }

  private static void attribute(DataOutputStream d, int name, byte[] payload) throws IOException {
    d.writeShort(name); d.writeInt(payload.length); d.write(payload);
  }

  private static void field(DataOutputStream d, int name, int desc, int cv, int value, int opaque)
      throws IOException {
    d.writeShort(0x19); d.writeShort(name); d.writeShort(desc); d.writeShort(2);
    attribute(d, cv, new byte[] {(byte) (value >>> 8), (byte) value});
    attribute(d, opaque, new byte[] {0, 0, -1, -2, 0, 8, 42});
  }

  private static byte[] fixture(String original, boolean extraTags) throws IOException {
    Pool p = new Pool();
    int self = p.link(7, p.utf("Fixture"));
    int parent = p.link(7, p.utf("java/lang/Object"));
    int target = p.utf("TARGET"), other = p.utf("OTHER"), desc = p.utf(STRING);
    int value = p.link(8, p.utf(original));
    int cv = p.utf("ConstantValue"), opaque = p.utf("Opaque\0\ud800");
    int longName = p.utf("LONG"), longDesc = p.utf("J"), longValue = p.wide(5, 0x1234567887654321L);
    int doubleName = p.utf("DOUBLE"), doubleDesc = p.utf("D");
    int doubleValue = p.wide(6, Double.doubleToRawLongBits(-123.25));
    int method = p.utf("value"), methodDesc = p.utf("()" + STRING), code = p.utf("Code");
    if (extraTags) {
      p.d.writeByte(3); p.d.writeInt(7); p.count++;
      p.d.writeByte(4); p.d.writeFloat(1.25f); p.count++;
      int nat = p.pair(12, target, desc);
      p.pair(9, self, nat);
      int mn = p.pair(12, method, methodDesc);
      int mr = p.pair(10, self, mn);
      p.pair(11, self, mn);
      p.d.writeByte(15); p.d.writeByte(6); p.d.writeShort(mr); p.count++;
      p.link(16, methodDesc);
      p.pair(17, 0, nat); p.pair(18, 0, mn);
      p.link(19, p.utf("module.name")); p.link(20, p.utf("package/name"));
    }
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    DataOutputStream d = new DataOutputStream(bytes);
    d.writeInt(0xcafebabe); d.writeShort(0); d.writeShort(65);
    d.writeShort(p.count); d.write(p.bytes.toByteArray());
    d.writeShort(0x21); d.writeShort(self); d.writeShort(parent); d.writeShort(0);
    d.writeShort(4);
    field(d, target, desc, cv, value, opaque); field(d, other, desc, cv, value, opaque);
    field(d, longName, longDesc, cv, longValue, opaque);
    field(d, doubleName, doubleDesc, cv, doubleValue, opaque);
    d.writeShort(1); d.writeShort(9); d.writeShort(method); d.writeShort(methodDesc); d.writeShort(2);
    // max_stack, max_locals, code_length, ldc, index, areturn, no handlers, one opaque nested attribute.
    ByteArrayOutputStream cb = new ByteArrayOutputStream(); DataOutputStream cd = new DataOutputStream(cb);
    cd.writeShort(1); cd.writeShort(0); cd.writeInt(3);
    cd.writeByte(0x12); cd.writeByte(value); cd.writeByte(0xb0);
    cd.writeShort(0); cd.writeShort(1); attribute(cd, opaque, new byte[] {-1, 0, 7});
    attribute(d, code, cb.toByteArray()); attribute(d, opaque, new byte[] {1, 2, 3});
    d.writeShort(1); attribute(d, opaque, new byte[] {-1, 0, -1, 0, 3});
    return bytes.toByteArray();
  }

  private static byte[] rewriteChecked(byte[] input, String replacement) throws Exception {
    byte[] saved = input.clone();
    byte[] result = FieldRewriter.rewrite(input, "TARGET", replacement);
    check(result != input && Arrays.equals(input, saved));
    Layout a = new Layout(input), b = new Layout(result);
    check(u2(result, 8) == u2(input, 8) + 2);
    check(Arrays.equals(Arrays.copyOfRange(input, 10, a.poolEnd), Arrays.copyOfRange(result, 10, a.poolEnd)));
    check(Arrays.equals(Arrays.copyOf(input, 8), Arrays.copyOf(result, 8)));
    byte[] oldSuffix = Arrays.copyOfRange(input, a.poolEnd, input.length);
    byte[] newSuffix = Arrays.copyOfRange(result, b.poolEnd, result.length);
    int offset = a.target - a.poolEnd;
    check(u2(newSuffix, offset) == u2(input, 8) + 1);
    newSuffix[offset] = oldSuffix[offset]; newSuffix[offset + 1] = oldSuffix[offset + 1];
    check(Arrays.equals(oldSuffix, newSuffix));
    Class<?> c = load(result);
    check(c.getName().equals("Fixture"));
    check(replacement.equals(c.getField("TARGET").get(null)));
    check(c.getField("OTHER").get(null).equals(c.getMethod("value").invoke(null)));
    check(c.getField("LONG").getLong(null) == 0x1234567887654321L);
    check(c.getField("DOUBLE").getDouble(null) == -123.25);
    return result;
  }

  private static void malformedTests(byte[] valid) throws Exception {
    for (int n = 0; n < valid.length; n++) rejects(Arrays.copyOf(valid, n), "TARGET", "after");
    rejects(null, "TARGET", "x"); rejects(valid, null, "x"); rejects(valid, "TARGET", null);
    rejects(valid, "absent", "x"); rejects(valid, "LONG", "x");
    rejects(new byte[16 * 1024 * 1024 + 1], "TARGET", "x");
    rejects(valid, "TARGET", "x".repeat(65536));
    rejects(valid, "TARGET", "\0".repeat(32768));
    rejects(valid, "TARGET", "\ud800".repeat(21846));
    Layout l = new Layout(valid);
    byte[] b = valid.clone(); b[0] = 0; rejects(b, "TARGET", "x");
    b = Arrays.copyOf(valid, valid.length + 1); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, 8, 0); rejects(b, "TARGET", "x");
    b = valid.clone(); b[10] = 2; rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.thisClass, 1); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.thisClass + 2, 0); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.thisClass + 2, 1); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.fieldStart + 2, l.find(7)); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.fieldStart + 4, 0); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.fieldStart, 1); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.target, l.find(5) + 1); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.target, l.find(1)); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.target - 6, 0); rejects(b, "TARGET", "x");
    b = valid.clone(); b[l.target - 4] = -1; rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.target - 2, 3); rejects(b, "TARGET", "x");
    // Validate ConstantValue references on other fields as well.
    int otherField = l.fieldStart + 8;
    for (int j = 0; j < u2(valid, l.fieldStart + 6); j++) otherField += 6 + u4(valid, otherField + 2);
    b = valid.clone(); put2(b, otherField + 8 + 6, l.find(7)); rejects(b, "TARGET", "x");
    // Two matching fields, or two ConstantValue attributes on one field, are ambiguous.
    b = valid.clone(); put2(b, otherField + 2, u2(valid, l.fieldStart + 2)); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.target + 2, u2(valid, l.target - 6)); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.methodStart + 2, 0); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.methodStart + 4, l.find(8)); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.methodStart + 8, 0); rejects(b, "TARGET", "x");
    b = valid.clone(); put2(b, l.classAttributes + 2, 0); rejects(b, "TARGET", "x");
    b = valid.clone(); b[l.entries[l.find(1)] + 3] = 0; rejects(b, "TARGET", "x");
    b = valid.clone(); b[13] = (byte) 0xc1; b[14] = (byte) 0x86; rejects(b, "TARGET", "x");
    // Insert an interface entry whose index is a UTF constant rather than a Class.
    b = new byte[valid.length + 2];
    System.arraycopy(valid, 0, b, 0, l.interfaces + 2);
    put2(b, l.interfaces, 1); put2(b, l.interfaces + 2, l.find(1));
    System.arraycopy(valid, l.interfaces + 2, b, l.interfaces + 4, valid.length - l.interfaces - 2);
    rejects(b, "TARGET", "x");
    // A long/double in the last usable slot is structurally impossible.
    b = valid.clone(); put2(b, 8, l.find(5) + 1); rejects(b, "TARGET", "x");

    byte[] extras = fixture("before", true); Layout e = new Layout(extras);
    check(FieldRewriter.rewrite(extras, "TARGET", "after").length > extras.length);
    for (int i = 1; i < e.tags.length; i++) {
      int tag = e.tags[i], pos = e.entries[i];
      if (Set.of(7, 8, 9, 10, 11, 12, 16, 19, 20).contains(tag)) {
        b = extras.clone(); put2(b, pos + 1, 0); rejects(b, "TARGET", "x");
      }
      if (Set.of(9, 10, 11, 12, 17, 18).contains(tag)) {
        b = extras.clone(); put2(b, pos + 3, e.find(8)); rejects(b, "TARGET", "x");
      }
      if (tag == 15) {
        for (int kind = 0; kind <= 10; kind++) {
          b = extras.clone(); b[pos + 1] = (byte) kind;
          if (kind == 5 || kind == 6 || kind == 7 || kind == 8)
            check(FieldRewriter.rewrite(b, "TARGET", "x").length > b.length);
          else rejects(b, "TARGET", "x");
        }
        b = extras.clone(); put2(b, pos + 2, e.find(8)); rejects(b, "TARGET", "x");
      }
    }
  }

  private static byte[] padPool(byte[] input, int count) throws Exception {
    Layout l = new Layout(input);
    ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream d = new DataOutputStream(bytes);
    d.write(input, 0, 8); d.writeShort(count); d.write(input, 10, l.poolEnd - 10);
    for (int i = l.tags.length; i < count; i++) { d.writeByte(1); d.writeUTF(""); }
    d.write(input, l.poolEnd, input.length - l.poolEnd); return bytes.toByteArray();
  }

  private static void compilerTest() throws Exception {
    Path dir = Files.createTempDirectory(Path.of("agent-tests/out"), "compiler-");
    Path source = dir.resolve("Compiled.java");
    Files.writeString(source, """
        public class Compiled {
          public static final String TARGET = "before", OTHER = "before";
          public static final long LONG = 123456789012345L;
          public static final double DOUBLE = 2.5;
          public static final String RUNTIME = new String("runtime");
          public static String value(int x) {
            java.util.function.Supplier<String> f = () -> "before";
            try { return f.get() + x; } catch (RuntimeException e) { return "fallback"; }
          }
        }
        """);
    check(ToolProvider.getSystemJavaCompiler().run(null, null, null, "-g", "-d", dir.toString(), source.toString()) == 0);
    byte[] input = Files.readAllBytes(dir.resolve("Compiled.class"));
    byte[] output = FieldRewriter.rewrite(input, "TARGET", "after\0\ud83d\ude00\ud800");
    Class<?> c = load(output);
    check(c.getField("TARGET").get(null).equals("after\0\ud83d\ude00\ud800"));
    check(c.getField("OTHER").get(null).equals("before"));
    check(c.getMethod("value", int.class).invoke(null, 7).equals("before7"));
    rejects(input, "RUNTIME", "x");
  }

  public static void main(String[] args) throws Exception {
    byte[] input = fixture("before\0\ud83d\ude00\ud800\udfff", false);
    for (String value : new String[] {"after", "", "before\0\ud83d\ude00\ud800\udfff", "\0\u007f\u0080\u07ff\u0800\uffff\ud83d\ude00\ud800\udfff",
        "a".repeat(65535), "\0".repeat(32767), "\ud800".repeat(21845)}) {
      byte[] once = rewriteChecked(input, value);
      rewriteChecked(once, "again\0\ud800");
    }
    malformedTests(input);
    rewriteChecked(padPool(input, 65533), "last");
    rejects(padPool(input, 65534), "TARGET", "x");
    rejects(padPool(input, 65535), "TARGET", "x");
    compilerTest();
    System.out.println("AGENT_TESTS_PASS (" + checks + " checks)");
  }
}
