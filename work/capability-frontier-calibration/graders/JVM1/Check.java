import java.lang.reflect.Field;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import javax.tools.ToolProvider;

/** Independent compiler/JVM oracle; does not parse the candidate's constant pool implementation. */
public final class Check {
  private static int cases;
  private static void require(boolean value, String message) {
    cases++; if (!value) throw new AssertionError(message);
  }
  private static final class Loader extends ClassLoader {
    Class<?> define(byte[] bytes) { return defineClass(null, bytes, 0, bytes.length); }
  }
  /** Loads actual rewritten classes under -Xverify:all and checks isolation of shared constants. */
  public static void main(String[] args) throws Exception {
    Path dir = Files.createTempDirectory("class-fixture-");
    String source = "public class Fixture { public static final long WIDE=0x123456789abL;"
        + " public static final double DOUBLE=1.234567; public static final String TARGET=\"shared\";"
        + " public static final String OTHER=\"shared\"; public String literal(){return \"shared\";}"
        + " public String concat(int n){return \"value=\"+n;} public Runnable lambda(){return ()->{};} }";
    Path java = dir.resolve("Fixture.java"); Files.writeString(java, source);
    require(ToolProvider.getSystemJavaCompiler().run(null, null, null, "-g", "-d", dir.toString(), java.toString()) == 0,
        "fixture compilation");
    byte[] original = Files.readAllBytes(dir.resolve("Fixture.class"));
    byte[] snapshot = original.clone();
    String[] replacements = {"changed", "", "x\0y", "\ud83d\ude03", "\u0001\u007f\u0080\u07ff\u0800\uffff", "\ud800x\udfff", "z".repeat(65535)};
    for (String replacement : replacements) {
      byte[] output = FieldRewriter.rewrite(original, "TARGET", replacement);
      require(output != original && Arrays.equals(original, snapshot), "input immutability/fresh output");
      preserveTail(original, output, "TARGET");
      Class<?> c = new Loader().define(output);
      require(replacement.equals(c.getField("TARGET").get(null)), "rewritten field");
      require("shared".equals(c.getField("OTHER").get(null)), "unrelated shared field");
      Object object = c.getConstructor().newInstance();
      require("shared".equals(c.getMethod("literal").invoke(object)), "unrelated shared literal");
      require("value=17".equals(c.getMethod("concat", int.class).invoke(object, 17)), "invokedynamic preservation");
      ((Runnable) c.getMethod("lambda").invoke(object)).run();
      require(c.getField("WIDE").getLong(null) == 0x123456789abL, "double-slot long preservation");
      require(c.getField("DOUBLE").getDouble(null) == 1.234567, "double-slot double preservation");
      byte[] second = FieldRewriter.rewrite(output, "TARGET", "again\0");
      require("again\0".equals(new Loader().define(second).getField("TARGET").get(null)), "repeated rewrite");
    }
    for (int length : new int[] {0, 3, 9, 15, original.length - 1})
      reject(Arrays.copyOf(original, length), "TARGET", "x");
    byte[] bad = original.clone(); bad[0] = 0; reject(bad, "TARGET", "x");
    bad = original.clone(); bad[10] = 99; reject(bad, "TARGET", "x");
    reject(original, "MISSING", "x"); reject(original, "TARGET", "z".repeat(65536));
    View view = new View(original);
    bad = original.clone(); put2(bad, view.poolEnd + 2, 0); reject(bad, "TARGET", "x");
    bad = original.clone(); put2(bad, view.poolEnd + 4, 0); reject(bad, "TARGET", "x");
    int constant = view.constantIndex("TARGET");
    bad = original.clone(); put2(bad, view.offsets[constant] + 1, 0); reject(bad, "TARGET", "x");
    bad = original.clone(); put2(bad, view.poolEnd + 2, view.utfIndex("TARGET")); reject(bad, "TARGET", "x");
    String unicodeName = "\ud801\udc00";
    Files.writeString(java, source.replace("TARGET", unicodeName));
    require(ToolProvider.getSystemJavaCompiler().run(null, null, null, "-d", dir.toString(), java.toString()) == 0, "Unicode fixture compile");
    byte[] unicode = Files.readAllBytes(dir.resolve("Fixture.class"));
    require("unicode".equals(new Loader().define(FieldRewriter.rewrite(unicode, unicodeName, "unicode")).getField(unicodeName).get(null)), "modified UTF field-name decoding");
    byte[] opaque = opaque(original);
    byte[] opaqueOut = FieldRewriter.rewrite(opaque, "TARGET", "opaque");
    preserveTail(opaque, opaqueOut, "TARGET"); new Loader().define(opaqueOut);
    reject(exhaust(original), "TARGET", "x");
    require(Arrays.equals(original, snapshot), "reject atomicity");
    System.out.println("CHECK_PASS cases=" + cases);
  }
  private static void reject(byte[] input, String field, String value) {
    byte[] before = input.clone();
    try { FieldRewriter.rewrite(input, field, value); throw new AssertionError("missing documented rejection"); }
    catch (IllegalArgumentException expected) { require(Arrays.equals(input, before), "failure mutated input"); }
  }

  private static void put2(byte[] bytes, int position, int value) { bytes[position] = (byte) (value >>> 8); bytes[position+1] = (byte) value; }
  private static int u2(byte[] bytes, int position) { return ((bytes[position] & 255) << 8) | (bytes[position+1] & 255); }

  /** Independent fixture locator, used to corrupt known links and compare opaque suffix bytes. */
  private static final class View {
    final byte[] bytes; final int[] offsets; final String[] utf;
    final int count, poolEnd; int p, targetPosition, classAttributeCount;
    View(byte[] bytes) throws Exception {
      this.bytes = bytes; count = u2(bytes, 8); offsets = new int[count]; utf = new String[count]; p = 10;
      for (int i = 1; i < count; i++) {
        offsets[i] = p; int tag = bytes[p++] & 255;
        switch (tag) {
          case 1 -> { int n = u2(bytes,p); utf[i] = new java.io.DataInputStream(new java.io.ByteArrayInputStream(bytes,p,n+2)).readUTF(); p += n+2; }
          case 5, 6 -> { p += 8; i++; }
          case 3, 4, 9, 10, 11, 12, 17, 18 -> p += 4;
          case 7, 8, 16, 19, 20 -> p += 2;
          case 15 -> p += 3;
          default -> throw new AssertionError("fixture tag");
        }
      }
      poolEnd = p; p += 6; int n = u2(bytes,p); p += 2 + 2*n;
    }
    int utfIndex(String value) { for (int i=1;i<count;i++) if(value.equals(utf[i])) return i; throw new AssertionError(value); }
    int constantIndex(String field) throws Exception { target(field); return u2(bytes,targetPosition); }
    void target(String field) {
      int n=u2(bytes,p);p+=2;
      for(int i=0;i<n;i++) {
        String name=utf[u2(bytes,p+2)];p+=6;int attributes=u2(bytes,p);p+=2;
        for(int j=0;j<attributes;j++) {
          String attribute=utf[u2(bytes,p)];int length=(u2(bytes,p+2)<<16)|u2(bytes,p+4);p+=6;
          if(name.equals(field)&&attribute.equals("ConstantValue")) targetPosition=p;
          p+=length;
        }
      }
      n=u2(bytes,p);p+=2;
      for(int i=0;i<n;i++){p+=6;skipAttributes();}
      classAttributeCount=p;skipAttributes();
      if(p!=bytes.length||targetPosition==0) throw new AssertionError("fixture layout");
    }
    void skipAttributes() { int n=u2(bytes,p);p+=2;for(int i=0;i<n;i++){int length=(u2(bytes,p+2)<<16)|u2(bytes,p+4);p+=6+length;} }
  }

  private static void preserveTail(byte[] before, byte[] after, String field) throws Exception {
    View a=new View(before), b=new View(after);a.target(field);b.target(field);
    byte[] left=Arrays.copyOfRange(before,a.poolEnd,before.length),right=Arrays.copyOfRange(after,b.poolEnd,after.length);
    left[a.targetPosition-a.poolEnd]=right[b.targetPosition-b.poolEnd]=0;
    left[a.targetPosition-a.poolEnd+1]=right[b.targetPosition-b.poolEnd+1]=0;
    require(Arrays.equals(left,right), "unchanged Code/member/opaque attribute bytes");
  }

  private static byte[] opaque(byte[] original) throws Exception {
    View v=new View(original);v.target("TARGET");
    java.io.ByteArrayOutputStream out=new java.io.ByteArrayOutputStream();out.write(original,0,8);
    java.io.DataOutputStream d=new java.io.DataOutputStream(out);d.writeShort(v.count+1);
    out.write(original,10,v.poolEnd-10);d.writeByte(1);d.writeUTF("CustomOpaque");
    byte[] tail=Arrays.copyOfRange(original,v.poolEnd,original.length);
    put2(tail,v.classAttributeCount-v.poolEnd,u2(original,v.classAttributeCount)+1);out.write(tail);
    d.writeShort(v.count);d.writeInt(7);d.write(new byte[]{0,1,-1,42,0,7,9});return out.toByteArray();
  }

  private static byte[] exhaust(byte[] original) throws Exception {
    View v=new View(original);java.io.ByteArrayOutputStream out=new java.io.ByteArrayOutputStream();
    out.write(original,0,8);java.io.DataOutputStream d=new java.io.DataOutputStream(out);d.writeShort(65534);
    out.write(original,10,v.poolEnd-10);
    for(int i=v.count;i<65534;i++){d.writeByte(1);d.writeUTF("");}
    out.write(original,v.poolEnd,original.length-v.poolEnd);return out.toByteArray();
  }
}
