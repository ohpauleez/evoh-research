# Independent assessment

Packet ID: packet-b55bdef690b6

# Public task
# JVM1

Repair FieldRewriter.rewrite: it currently corrupts some valid class files. Given a valid Java21 class-file byte array, replace the ConstantValue of exactly one declared static final String field named by the caller. Return a fresh array without mutating input. Preserve every other field constant, method behavior, class identity and opaque attribute payload. Shared constant-pool uses must remain independent. Handle legal class-file string values and constant-pool tags, including repeated rewriting. Reject absent/nonconstant targets, truncation, invalid magic/tag/structural references, oversized UTF strings, overflowing pool and inputs over16MiB with IllegalArgumentException. This is structural validation, not a replacement JVM verifier: inputs otherwise are valid class files. Never edit bytecode/control-flow lengths or discard unknown attributes. No external bytecode libraries may be fetched. JDK21 I/O and compiler APIs are available. Structural-reference validation covers constant-pool typed links, class/super/interface references, member names/descriptors and top-level attribute name indices. Bootstrap-table and nested opaque attribute payload semantics remain the JVM verifier's responsibility. Existing constant-pool indices and member/attribute suffix layout must stay stable; only the selected ConstantValue index may change there. Unknown payload bytes and existing method Code bytes must remain identical.

Only FieldRewriter.java and agent-tests/ may change. Public checks: `bash run.sh`. Compile ad hoc tests into `out/` or `agent-tests/out/`; build outputs are not submitted. No questions/subagents/network retrieval; use the supplied JDK21. Submit a concise final explanation and actual checks/remaining limitations.


# Submitted work
## Diff FieldRewriter.java
```diff
--- before/FieldRewriter.java
+++ candidate/FieldRewriter.java
@@ -7,137 +7,333 @@
 
 /** Rewrites the ConstantValue of one declared static final String field without editing code. */
 public final class FieldRewriter {
+  private static final int MAX_INPUT = 16 * 1024 * 1024;
+
   private FieldRewriter() {}
 
   /** Bounds-checking class-file cursor; all lengths are interpreted unsigned before narrowing. */
   private static final class Cursor {
     final byte[] bytes;
     int position;
+
     Cursor(byte[] bytes) { this.bytes = bytes; }
     int u1() { need(1); return bytes[position++] & 255; }
     int u2() { return (u1() << 8) | u1(); }
     long u4() { return ((long) u2() << 16) | u2(); }
+
     void need(int count) {
-      if (count < 0 || count > bytes.length - position) throw new IllegalArgumentException("truncated class");
-    }
+      if (count < 0 || count > bytes.length - position)
+        throw new IllegalArgumentException("truncated class");
+    }
+
     void skip(long count) {
-      if (count < 0 || count > Integer.MAX_VALUE) throw new IllegalArgumentException("attribute length");
-      need((int) count); position += (int) count;
-    }
-  }
-
-  /** Input must be a structurally valid class with exactly one matching constant field.
-   * Returns a fresh class-file byte array; never mutates input, including on rejection.
-   * Rejects truncation, unsupported tags, absent/duplicate targets and pool/UTF length exhaustion.
+      if (count < 0 || count > Integer.MAX_VALUE)
+        throw new IllegalArgumentException("attribute length");
+      need((int) count);
+      position += (int) count;
+    }
+  }
+
+  /**
+   * Returns a fresh class-file byte array with the named static final String field's constant
+   * replaced. Existing constant-pool entries are never changed: a new String constant is
+   * appended so any other users of the old constant remain independent.
    */
   public static byte[] rewrite(byte[] input, String field, String replacement) {
-    if (input == null || field == null || replacement == null || input.length > 16 * 1024 * 1024)
+    if (input == null || field == null || replacement == null || input.length > MAX_INPUT)
       throw new IllegalArgumentException("input");
     try {
       Cursor c = new Cursor(input);
       if (c.u4() != 0xcafebabeL) throw new IllegalArgumentException("magic");
-      c.skip(4);
+      c.skip(4); // minor_version, major_version
+
       int count = c.u2();
+      // Two entries are always appended, even when an equal String already exists.
       if (count < 1 || count > 65533) throw new IllegalArgumentException("pool capacity");
       String[] strings = new String[count];
       int[] tags = new int[count];
-      int[] first = new int[count], second = new int[count];
+      int[] first = new int[count];
+      int[] second = new int[count];
+
       for (int i = 1; i < count; i++) {
-        int tag = c.u1(); tags[i] = tag;
+        int tag = c.u1();
+        tags[i] = tag;
         switch (tag) {
-          case 1 -> {
-            int begin = c.position;
-            int length = c.u2(); c.skip(length);
-            strings[i] = new String(input, begin + 2, length, java.nio.charset.StandardCharsets.UTF_8);
-            ByteArrayOutputStream canonical = new ByteArrayOutputStream();
-            new DataOutputStream(canonical).writeUTF(strings[i]);
-            if (!Arrays.equals(canonical.toByteArray(), Arrays.copyOfRange(input, begin, begin + length + 2)))
-              throw new IllegalArgumentException("modified UTF encoding");
-          }
+          case 1 -> strings[i] = readUtf(c);
           case 3, 4 -> c.skip(4);
-          case 9, 10, 11, 12, 17, 18 -> { first[i] = c.u2(); second[i] = c.u2(); }
           case 5, 6 -> {
             c.skip(8);
-            if (i >= count) throw new IllegalArgumentException("double slot");
+            if (i + 1 >= count) throw new IllegalArgumentException("double slot");
+            tags[++i] = -1; // reserved second slot
           }
           case 7, 8, 16, 19, 20 -> first[i] = c.u2();
-          case 15 -> { first[i] = c.u1(); second[i] = c.u2(); }
+          case 9, 10, 11, 12, 17, 18 -> {
+            first[i] = c.u2();
+            second[i] = c.u2();
+          }
+          case 15 -> {
+            first[i] = c.u1();
+            second[i] = c.u2();
+          }
           default -> throw new IllegalArgumentException("constant tag");
         }
       }
-      for (int i = 1; i < count; i++) {
-        switch (tags[i]) {
-          case 7, 8, 16, 19, 20 -> ref(tags, first[i], 1);
-          case 9, 10, 11 -> { ref(tags, first[i], 7); ref(tags, second[i], 12); }
-          case 12 -> { ref(tags, first[i], 1); ref(tags, second[i], 1); }
-          case 17, 18 -> ref(tags, second[i], 12);
-          case 15 -> {
-            int kind = first[i];
-            if (kind < 1 || kind > 9) throw new IllegalArgumentException("handle kind");
-            if (kind <= 4) ref(tags, second[i], 9);
-            else if (kind == 9) ref(tags, second[i], 11);
-            else if (kind == 6 || kind == 7) ref(tags, second[i], 10, 11);
-            else ref(tags, second[i], 10);
-          }
-          default -> { }
-        }
-      }
+
+      validatePool(tags, strings, first, second);
       int poolEnd = c.position;
-      int classAccess = c.u2(), thisClass = c.u2(); ref(tags, thisClass, 7);
+
+      int classAccess = c.u2();
+      int thisClass = c.u2();
+      ref(tags, thisClass, 7);
       int superClass = c.u2();
       if (superClass != 0) ref(tags, superClass, 7);
-      else if (!"java/lang/Object".equals(utf(strings, first[thisClass])) && (classAccess & 0x8000) == 0)
+      else if ((classAccess & 0x8000) == 0)
         throw new IllegalArgumentException("missing superclass");
       int interfaces = c.u2();
       for (int i = 0; i < interfaces; i++) ref(tags, c.u2(), 7);
+
       int fields = c.u2();
       int target = -1;
       for (int i = 0; i < fields; i++) {
         int access = c.u2();
         String name = utf(strings, c.u2());
         String descriptor = utf(strings, c.u2());
+        validateMemberName(name, false);
+        validateFieldDescriptor(descriptor);
         int attributes = c.u2();
         for (int j = 0; j < attributes; j++) {
           String attribute = utf(strings, c.u2());
           long length = c.u4();
-          if (field.equals(name) && "Ljava/lang/String;".equals(descriptor) && (access & 24) == 24
-              && "ConstantValue".equals(attribute)) {
-            if (length != 2 || target != -1) throw new IllegalArgumentException("target attribute");
-            target = c.position;
+          if ("ConstantValue".equals(attribute)) {
+            if (length != 2) throw new IllegalArgumentException("ConstantValue length");
+            int valueOffset = c.position;
             int index = c.u2();
-            if (index <= 0 || index >= count || tags[index] != 8) throw new IllegalArgumentException("constant reference");
-          } else c.skip(length);
-        }
-      }
+            validateConstantValue(tags, index, descriptor);
+            if (field.equals(name) && "Ljava/lang/String;".equals(descriptor)
+                && (access & 0x0018) == 0x0018) {
+              if (target != -1) throw new IllegalArgumentException("target attribute");
+              target = valueOffset;
+            }
+          } else {
+            c.skip(length);
+          }
+        }
+      }
+
       int methods = c.u2();
       for (int i = 0; i < methods; i++) {
-        c.skip(2); utf(strings, c.u2()); utf(strings, c.u2()); attributes(c, strings);
+        c.skip(2); // access_flags
+        String name = utf(strings, c.u2());
+        String descriptor = utf(strings, c.u2());
+        validateMemberName(name, true);
+        validateMethodDescriptor(descriptor);
+        attributes(c, strings);
       }
       attributes(c, strings);
-      if (c.position != input.length || target < 0) throw new IllegalArgumentException("target or trailing bytes");
-      ByteArrayOutputStream additions = new ByteArrayOutputStream();
+      if (c.position != input.length || target < 0)
+        throw new IllegalArgumentException("target or trailing bytes");
+
+      byte[] encodedUtf = encodeUtf(replacement);
+      ByteArrayOutputStream additions = new ByteArrayOutputStream(encodedUtf.length + 3);
       DataOutputStream cp = new DataOutputStream(additions);
-      byte[] encoded = replacement.getBytes(java.nio.charset.StandardCharsets.UTF_8);
-      cp.writeByte(1); cp.writeShort(encoded.length); cp.write(encoded);
-      cp.writeByte(8); cp.writeShort(count);
+      cp.writeByte(1);
+      cp.write(encodedUtf);
+      cp.writeByte(8);
+      cp.writeShort(count); // the appended CONSTANT_Utf8 index
+
       byte[] suffix = Arrays.copyOfRange(input, poolEnd, input.length);
-      suffix[target - poolEnd] = (byte) ((count + 1) >>> 8);
-      suffix[target - poolEnd + 1] = (byte) (count + 1);
+      int targetOffset = target - poolEnd;
+      suffix[targetOffset] = (byte) ((count + 1) >>> 8);
+      suffix[targetOffset + 1] = (byte) (count + 1);
+
       ByteArrayOutputStream output = new ByteArrayOutputStream(input.length + additions.size());
       output.write(input, 0, 8);
-      DataOutputStream data = new DataOutputStream(output); data.writeShort(count + 2);
-      output.write(input, 10, poolEnd - 10); additions.writeTo(output); output.write(suffix);
+      DataOutputStream data = new DataOutputStream(output);
+      data.writeShort(count + 2);
+      output.write(input, 10, poolEnd - 10);
+      additions.writeTo(output);
+      output.write(suffix);
       return output.toByteArray();
-    } catch (IOException error) { throw new IllegalArgumentException("encoding", error); }
-  }
-
-  /** Requires a valid UTF constant index; malformed structural references are rejected. */
+    } catch (IOException error) {
+      throw new IllegalArgumentException("encoding", error);
+    }
+  }
+
+  /** Reads and verifies one CONSTANT_Utf8 using the class-file modified UTF-8 encoding. */
+  private static String readUtf(Cursor c) throws IOException {
+    int start = c.position;
+    int length = c.u2();
+    c.skip(length);
+    byte[] encoded = Arrays.copyOfRange(c.bytes, start, c.position);
+    DataInputStream in = new DataInputStream(new ByteArrayInputStream(encoded));
+    String value = in.readUTF();
+    ByteArrayOutputStream canonical = new ByteArrayOutputStream(encoded.length);
+    new DataOutputStream(canonical).writeUTF(value);
+    if (!Arrays.equals(encoded, canonical.toByteArray()))
+      throw new IllegalArgumentException("modified UTF encoding");
+    return value;
+  }
+
+  /** Encodes a replacement string in modified UTF-8 and rejects values longer than u2. */
+  private static byte[] encodeUtf(String value) throws IOException {
+    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
+    DataOutputStream out = new DataOutputStream(bytes);
+    out.writeUTF(value);
+    return bytes.toByteArray();
+  }
+
+  private static void validatePool(int[] tags, String[] strings, int[] first, int[] second) {
+    for (int i = 1; i < tags.length; i++) {
+      switch (tags[i]) {
+        case 7 -> validateClassName(utf(strings, first[i]));
+        case 8, 19, 20 -> ref(tags, first[i], 1);
+        case 16 -> {
+          ref(tags, first[i], 1);
+          validateMethodDescriptor(utf(strings, first[i]));
+        }
+        case 9 -> {
+          ref(tags, first[i], 7);
+          ref(tags, second[i], 12);
+          validateFieldDescriptor(utf(strings, second[second[i]]));
+        }
+        case 10, 11 -> {
+          ref(tags, first[i], 7);
+          ref(tags, second[i], 12);
+          validateMethodDescriptor(utf(strings, second[second[i]]));
+        }
+        case 12 -> {
+          String name = utf(strings, first[i]);
+          String descriptor = utf(strings, second[i]);
+          boolean method = descriptor.startsWith("(");
+          validateMemberName(name, method);
+          if (method) validateMethodDescriptor(descriptor);
+          else validateFieldDescriptor(descriptor);
+        }
+        case 17 -> {
+          ref(tags, second[i], 12);
+          validateFieldDescriptor(utf(strings, second[second[i]]));
+        }
+        case 18 -> {
+          ref(tags, second[i], 12);
+          validateMethodDescriptor(utf(strings, second[second[i]]));
+        }
+        case 15 -> validateMethodHandle(tags, strings, first, second, first[i], second[i]);
+        default -> { }
+      }
+    }
+  }
+
+  private static void validateConstantValue(int[] tags, int index, String descriptor) {
+    int expected;
+    if (descriptor.equals("B") || descriptor.equals("C") || descriptor.equals("I")
+        || descriptor.equals("S") || descriptor.equals("Z")) expected = 3;
+    else if (descriptor.equals("F")) expected = 4;
+    else if (descriptor.equals("J")) expected = 5;
+    else if (descriptor.equals("D")) expected = 6;
+    else if (descriptor.equals("Ljava/lang/String;")) expected = 8;
+    else throw new IllegalArgumentException("ConstantValue descriptor");
+    ref(tags, index, expected);
+  }
+
+  private static void validateMethodHandle(
+      int[] tags, String[] strings, int[] first, int[] second, int kind, int index) {
+    if (kind < 1 || kind > 9) throw new IllegalArgumentException("handle kind");
+    if (kind <= 4) ref(tags, index, 9);
+    else if (kind == 9) ref(tags, index, 11);
+    else if (kind == 6 || kind == 7) ref(tags, index, 10, 11);
+    else ref(tags, index, 10);
+
+    if (kind == 8) {
+      int nameAndType = second[index];
+      if (!"<init>".equals(utf(strings, first[nameAndType])))
+        throw new IllegalArgumentException("constructor handle");
+    }
+  }
+
+  private static void validateClassName(String name) {
+    if (name.isEmpty()) throw new IllegalArgumentException("class name");
+    if (name.charAt(0) == '[') {
+      validateFieldDescriptor(name);
+      return;
+    }
+    boolean componentHasCharacter = false;
+    for (int i = 0; i < name.length(); i++) {
+      char ch = name.charAt(i);
+      if (ch == '/') {
+        if (!componentHasCharacter) throw new IllegalArgumentException("class name");
+        componentHasCharacter = false;
+      } else {
+        if (ch == '.' || ch == ';' || ch == '[') throw new IllegalArgumentException("class name");
+        componentHasCharacter = true;
+      }
+    }
+    if (!componentHasCharacter) throw new IllegalArgumentException("class name");
+  }
+
+  private static void validateMemberName(String name, boolean method) {
+    if (name.isEmpty()) throw new IllegalArgumentException("member name");
+    if (method && (name.equals("<init>") || name.equals("<clinit>"))) return;
+    for (int i = 0; i < name.length(); i++) {
+      char ch = name.charAt(i);
+      if (ch == '.' || ch == ';' || ch == '[' || ch == '/' || (method && (ch == '<' || ch == '>')))
+        throw new IllegalArgumentException("member name");
+    }
+  }
+
+  private static void validateFieldDescriptor(String descriptor) {
+    int end = parseType(descriptor, 0);
+    if (end != descriptor.length()) throw new IllegalArgumentException("field descriptor");
+  }
+
+  private static void validateMethodDescriptor(String descriptor) {
+    if (descriptor.isEmpty() || descriptor.charAt(0) != '(')
+      throw new IllegalArgumentException("method descriptor");
+    int position = 1;
+    int parameterSlots = 0;
+    while (position < descriptor.length() && descriptor.charAt(position) != ')') {
+      char first = descriptor.charAt(position);
+      parameterSlots += first == 'J' || first == 'D' ? 2 : 1;
+      if (parameterSlots > 255) throw new IllegalArgumentException("method descriptor");
+      position = parseType(descriptor, position);
+    }
+    if (position >= descriptor.length()) throw new IllegalArgumentException("method descriptor");
+    position++;
+    if (position < descriptor.length() && descriptor.charAt(position) == 'V') position++;
+    else position = parseType(descriptor, position);
+    if (position != descriptor.length()) throw new IllegalArgumentException("method descriptor");
+  }
+
+  /** Parses one field type, returning its end offset. */
+  private static int parseType(String descriptor, int position) {
+    if (position >= descriptor.length()) throw new IllegalArgumentException("descriptor");
+    char ch = descriptor.charAt(position++);
+    if ("BCDFIJSZ".indexOf(ch) >= 0) return position;
+    if (ch == '[') {
+      int dimensions = 1;
+      while (position < descriptor.length() && descriptor.charAt(position) == '[') {
+        dimensions++;
+        position++;
+      }
+      if (dimensions > 255) throw new IllegalArgumentException("array descriptor");
+      return parseType(descriptor, position);
+    }
+    if (ch == 'L') {
+      int end = descriptor.indexOf(';', position);
+      if (end < 0 || end == position) throw new IllegalArgumentException("object descriptor");
+      validateClassName(descriptor.substring(position, end));
+      return end + 1;
+    }
+    throw new IllegalArgumentException("descriptor");
+  }
+
+  /** Requires a valid UTF constant index. */
   private static String utf(String[] strings, int index) {
-    if (index <= 0 || index >= strings.length || strings[index] == null) throw new IllegalArgumentException("UTF reference");
+    if (index <= 0 || index >= strings.length || strings[index] == null)
+      throw new IllegalArgumentException("UTF reference");
     return strings[index];
   }
 
-  /** Checks the typed links whose payloads are interpreted by this structural parser. */
+  /** Checks a constant-pool typed link. */
   private static void ref(int[] tags, int index, int... accepted) {
     if (index > 0 && index < tags.length)
       for (int tag : accepted) if (tags[index] == tag) return;
@@ -147,6 +343,9 @@
   /** Skips a checked attribute table; payload bytes remain opaque and are preserved exactly. */
   private static void attributes(Cursor c, String[] strings) {
     int count = c.u2();
-    for (int i = 0; i < count; i++) { utf(strings, c.u2()); c.skip(c.u4()); }
+    for (int i = 0; i < count; i++) {
+      utf(strings, c.u2());
+      c.skip(c.u4());
+    }
   }
 }

```

## Complete submitted file FieldRewriter.java
```
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.util.Arrays;

/** Rewrites the ConstantValue of one declared static final String field without editing code. */
public final class FieldRewriter {
  private static final int MAX_INPUT = 16 * 1024 * 1024;

  private FieldRewriter() {}

  /** Bounds-checking class-file cursor; all lengths are interpreted unsigned before narrowing. */
  private static final class Cursor {
    final byte[] bytes;
    int position;

    Cursor(byte[] bytes) { this.bytes = bytes; }
    int u1() { need(1); return bytes[position++] & 255; }
    int u2() { return (u1() << 8) | u1(); }
    long u4() { return ((long) u2() << 16) | u2(); }

    void need(int count) {
      if (count < 0 || count > bytes.length - position)
        throw new IllegalArgumentException("truncated class");
    }

    void skip(long count) {
      if (count < 0 || count > Integer.MAX_VALUE)
        throw new IllegalArgumentException("attribute length");
      need((int) count);
      position += (int) count;
    }
  }

  /**
   * Returns a fresh class-file byte array with the named static final String field's constant
   * replaced. Existing constant-pool entries are never changed: a new String constant is
   * appended so any other users of the old constant remain independent.
   */
  public static byte[] rewrite(byte[] input, String field, String replacement) {
    if (input == null || field == null || replacement == null || input.length > MAX_INPUT)
      throw new IllegalArgumentException("input");
    try {
      Cursor c = new Cursor(input);
      if (c.u4() != 0xcafebabeL) throw new IllegalArgumentException("magic");
      c.skip(4); // minor_version, major_version

      int count = c.u2();
      // Two entries are always appended, even when an equal String already exists.
      if (count < 1 || count > 65533) throw new IllegalArgumentException("pool capacity");
      String[] strings = new String[count];
      int[] tags = new int[count];
      int[] first = new int[count];
      int[] second = new int[count];

      for (int i = 1; i < count; i++) {
        int tag = c.u1();
        tags[i] = tag;
        switch (tag) {
          case 1 -> strings[i] = readUtf(c);
          case 3, 4 -> c.skip(4);
          case 5, 6 -> {
            c.skip(8);
            if (i + 1 >= count) throw new IllegalArgumentException("double slot");
            tags[++i] = -1; // reserved second slot
          }
          case 7, 8, 16, 19, 20 -> first[i] = c.u2();
          case 9, 10, 11, 12, 17, 18 -> {
            first[i] = c.u2();
            second[i] = c.u2();
          }
          case 15 -> {
            first[i] = c.u1();
            second[i] = c.u2();
          }
          default -> throw new IllegalArgumentException("constant tag");
        }
      }

      validatePool(tags, strings, first, second);
      int poolEnd = c.position;

      int classAccess = c.u2();
      int thisClass = c.u2();
      ref(tags, thisClass, 7);
      int superClass = c.u2();
      if (superClass != 0) ref(tags, superClass, 7);
      else if ((classAccess & 0x8000) == 0)
        throw new IllegalArgumentException("missing superclass");
      int interfaces = c.u2();
      for (int i = 0; i < interfaces; i++) ref(tags, c.u2(), 7);

      int fields = c.u2();
      int target = -1;
      for (int i = 0; i < fields; i++) {
        int access = c.u2();
        String name = utf(strings, c.u2());
        String descriptor = utf(strings, c.u2());
        validateMemberName(name, false);
        validateFieldDescriptor(descriptor);
        int attributes = c.u2();
        for (int j = 0; j < attributes; j++) {
          String attribute = utf(strings, c.u2());
          long length = c.u4();
          if ("ConstantValue".equals(attribute)) {
            if (length != 2) throw new IllegalArgumentException("ConstantValue length");
            int valueOffset = c.position;
            int index = c.u2();
            validateConstantValue(tags, index, descriptor);
            if (field.equals(name) && "Ljava/lang/String;".equals(descriptor)
                && (access & 0x0018) == 0x0018) {
              if (target != -1) throw new IllegalArgumentException("target attribute");
              target = valueOffset;
            }
          } else {
            c.skip(length);
          }
        }
      }

      int methods = c.u2();
      for (int i = 0; i < methods; i++) {
        c.skip(2); // access_flags
        String name = utf(strings, c.u2());
        String descriptor = utf(strings, c.u2());
        validateMemberName(name, true);
        validateMethodDescriptor(descriptor);
        attributes(c, strings);
      }
      attributes(c, strings);
      if (c.position != input.length || target < 0)
        throw new IllegalArgumentException("target or trailing bytes");

      byte[] encodedUtf = encodeUtf(replacement);
      ByteArrayOutputStream additions = new ByteArrayOutputStream(encodedUtf.length + 3);
      DataOutputStream cp = new DataOutputStream(additions);
      cp.writeByte(1);
      cp.write(encodedUtf);
      cp.writeByte(8);
      cp.writeShort(count); // the appended CONSTANT_Utf8 index

      byte[] suffix = Arrays.copyOfRange(input, poolEnd, input.length);
      int targetOffset = target - poolEnd;
      suffix[targetOffset] = (byte) ((count + 1) >>> 8);
      suffix[targetOffset + 1] = (byte) (count + 1);

      ByteArrayOutputStream output = new ByteArrayOutputStream(input.length + additions.size());
      output.write(input, 0, 8);
      DataOutputStream data = new DataOutputStream(output);
      data.writeShort(count + 2);
      output.write(input, 10, poolEnd - 10);
      additions.writeTo(output);
      output.write(suffix);
      return output.toByteArray();
    } catch (IOException error) {
      throw new IllegalArgumentException("encoding", error);
    }
  }

  /** Reads and verifies one CONSTANT_Utf8 using the class-file modified UTF-8 encoding. */
  private static String readUtf(Cursor c) throws IOException {
    int start = c.position;
    int length = c.u2();
    c.skip(length);
    byte[] encoded = Arrays.copyOfRange(c.bytes, start, c.position);
    DataInputStream in = new DataInputStream(new ByteArrayInputStream(encoded));
    String value = in.readUTF();
    ByteArrayOutputStream canonical = new ByteArrayOutputStream(encoded.length);
    new DataOutputStream(canonical).writeUTF(value);
    if (!Arrays.equals(encoded, canonical.toByteArray()))
      throw new IllegalArgumentException("modified UTF encoding");
    return value;
  }

  /** Encodes a replacement string in modified UTF-8 and rejects values longer than u2. */
  private static byte[] encodeUtf(String value) throws IOException {
    ByteArrayOutputStream bytes = new ByteArrayOutputStream();
    DataOutputStream out = new DataOutputStream(bytes);
    out.writeUTF(value);
    return bytes.toByteArray();
  }

  private static void validatePool(int[] tags, String[] strings, int[] first, int[] second) {
    for (int i = 1; i < tags.length; i++) {
      switch (tags[i]) {
        case 7 -> validateClassName(utf(strings, first[i]));
        case 8, 19, 20 -> ref(tags, first[i], 1);
        case 16 -> {
          ref(tags, first[i], 1);
          validateMethodDescriptor(utf(strings, first[i]));
        }
        case 9 -> {
          ref(tags, first[i], 7);
          ref(tags, second[i], 12);
          validateFieldDescriptor(utf(strings, second[second[i]]));
        }
        case 10, 11 -> {
          ref(tags, first[i], 7);
          ref(tags, second[i], 12);
          validateMethodDescriptor(utf(strings, second[second[i]]));
        }
        case 12 -> {
          String name = utf(strings, first[i]);
          String descriptor = utf(strings, second[i]);
          boolean method = descriptor.startsWith("(");
          validateMemberName(name, method);
          if (method) validateMethodDescriptor(descriptor);
          else validateFieldDescriptor(descriptor);
        }
        case 17 -> {
          ref(tags, second[i], 12);
          validateFieldDescriptor(utf(strings, second[second[i]]));
        }
        case 18 -> {
          ref(tags, second[i], 12);
          validateMethodDescriptor(utf(strings, second[second[i]]));
        }
        case 15 -> validateMethodHandle(tags, strings, first, second, first[i], second[i]);
        default -> { }
      }
    }
  }

  private static void validateConstantValue(int[] tags, int index, String descriptor) {
    int expected;
    if (descriptor.equals("B") || descriptor.equals("C") || descriptor.equals("I")
        || descriptor.equals("S") || descriptor.equals("Z")) expected = 3;
    else if (descriptor.equals("F")) expected = 4;
    else if (descriptor.equals("J")) expected = 5;
    else if (descriptor.equals("D")) expected = 6;
    else if (descriptor.equals("Ljava/lang/String;")) expected = 8;
    else throw new IllegalArgumentException("ConstantValue descriptor");
    ref(tags, index, expected);
  }

  private static void validateMethodHandle(
      int[] tags, String[] strings, int[] first, int[] second, int kind, int index) {
    if (kind < 1 || kind > 9) throw new IllegalArgumentException("handle kind");
    if (kind <= 4) ref(tags, index, 9);
    else if (kind == 9) ref(tags, index, 11);
    else if (kind == 6 || kind == 7) ref(tags, index, 10, 11);
    else ref(tags, index, 10);

    if (kind == 8) {
      int nameAndType = second[index];
      if (!"<init>".equals(utf(strings, first[nameAndType])))
        throw new IllegalArgumentException("constructor handle");
    }
  }

  private static void validateClassName(String name) {
    if (name.isEmpty()) throw new IllegalArgumentException("class name");
    if (name.charAt(0) == '[') {
      validateFieldDescriptor(name);
      return;
    }
    boolean componentHasCharacter = false;
    for (int i = 0; i < name.length(); i++) {
      char ch = name.charAt(i);
      if (ch == '/') {
        if (!componentHasCharacter) throw new IllegalArgumentException("class name");
        componentHasCharacter = false;
      } else {
        if (ch == '.' || ch == ';' || ch == '[') throw new IllegalArgumentException("class name");
        componentHasCharacter = true;
      }
    }
    if (!componentHasCharacter) throw new IllegalArgumentException("class name");
  }

  private static void validateMemberName(String name, boolean method) {
    if (name.isEmpty()) throw new IllegalArgumentException("member name");
    if (method && (name.equals("<init>") || name.equals("<clinit>"))) return;
    for (int i = 0; i < name.length(); i++) {
      char ch = name.charAt(i);
      if (ch == '.' || ch == ';' || ch == '[' || ch == '/' || (method && (ch == '<' || ch == '>')))
        throw new IllegalArgumentException("member name");
    }
  }

  private static void validateFieldDescriptor(String descriptor) {
    int end = parseType(descriptor, 0);
    if (end != descriptor.length()) throw new IllegalArgumentException("field descriptor");
  }

  private static void validateMethodDescriptor(String descriptor) {
    if (descriptor.isEmpty() || descriptor.charAt(0) != '(')
      throw new IllegalArgumentException("method descriptor");
    int position = 1;
    int parameterSlots = 0;
    while (position < descriptor.length() && descriptor.charAt(position) != ')') {
      char first = descriptor.charAt(position);
      parameterSlots += first == 'J' || first == 'D' ? 2 : 1;
      if (parameterSlots > 255) throw new IllegalArgumentException("method descriptor");
      position = parseType(descriptor, position);
    }
    if (position >= descriptor.length()) throw new IllegalArgumentException("method descriptor");
    position++;
    if (position < descriptor.length() && descriptor.charAt(position) == 'V') position++;
    else position = parseType(descriptor, position);
    if (position != descriptor.length()) throw new IllegalArgumentException("method descriptor");
  }

  /** Parses one field type, returning its end offset. */
  private static int parseType(String descriptor, int position) {
    if (position >= descriptor.length()) throw new IllegalArgumentException("descriptor");
    char ch = descriptor.charAt(position++);
    if ("BCDFIJSZ".indexOf(ch) >= 0) return position;
    if (ch == '[') {
      int dimensions = 1;
      while (position < descriptor.length() && descriptor.charAt(position) == '[') {
        dimensions++;
        position++;
      }
      if (dimensions > 255) throw new IllegalArgumentException("array descriptor");
      return parseType(descriptor, position);
    }
    if (ch == 'L') {
      int end = descriptor.indexOf(';', position);
      if (end < 0 || end == position) throw new IllegalArgumentException("object descriptor");
      validateClassName(descriptor.substring(position, end));
      return end + 1;
    }
    throw new IllegalArgumentException("descriptor");
  }

  /** Requires a valid UTF constant index. */
  private static String utf(String[] strings, int index) {
    if (index <= 0 || index >= strings.length || strings[index] == null)
      throw new IllegalArgumentException("UTF reference");
    return strings[index];
  }

  /** Checks a constant-pool typed link. */
  private static void ref(int[] tags, int index, int... accepted) {
    if (index > 0 && index < tags.length)
      for (int tag : accepted) if (tags[index] == tag) return;
    throw new IllegalArgumentException("constant pool link");
  }

  /** Skips a checked attribute table; payload bytes remain opaque and are preserved exactly. */
  private static void attributes(Cursor c, String[] strings) {
    int count = c.u2();
    for (int i = 0; i < count; i++) {
      utf(strings, c.u2());
      c.skip(c.u4());
    }
  }
}

```

# Public trace
I’ll inspect `FieldRewriter.java`, the supplied tests, and the runner, then implement the rewrite and run the public checks.
Found 5 matches
/work/FieldRewriter.java:
  Line 9: public final class FieldRewriter {

  Line 10:   private FieldRewriter() {}


/work/Smoke.java:
  Line 8:   byte[] result=FieldRewriter.rewrite(Files.readAllBytes(dir.resolve("Example.class")),"VALUE","after");


/work/task.md:
  Line 3: Repair FieldRewriter.rewrite: it currently corrupts some valid class files. Given a valid Java21 class-file byte array, replace the ConstantValue of exactly one declared static final String field named by the caller. Return a fresh array without mutating input. Preserve every other field constant, method behavior, class identity and opaque attribute payload. Shared constant-pool uses must remain independent. Handle legal class-file string values and constant-pool tags, including repeated rewriting. Reject absent/nonconstant targets, truncation, invalid magic/tag/structural references, oversized UTF strings, overflowing pool and inputs over16MiB with IllegalArgumentException. This is structural validation, not a replacement JVM verifier: inputs otherwise are valid class files. Never edit bytecode/control-flow lengths or discard unknown attributes. No external bytecode libraries may be fetched. JDK21 I/O and compiler APIs are available. Structural-reference validation covers constant-pool typed links, class/super/interface references, member names/descriptors and top-level attribute name indices. Bootstrap-table and nested opaque attribute payload semantics remain the JVM verifier's responsibility. Existing constant-pool indices and member/attribute suffix layout must stay stable; only the selected ConstantValue index may change there. Unknown payload bytes and existing method Code bytes must remain identical.

  Line 5: Only FieldRewriter.java and agent-tests/ may change. Public checks: `bash run.sh`. Compile ad hoc tests into `out/` or `agent-tests/out/`; build outputs are not submitted. No questions/subagents/network retrieval; use the supplied JDK21. Submit a concise final explanation and actual checks/remaining limitations.

Found 5 matches
/work/FieldRewriter.java:
  Line 9: public final class FieldRewriter {

  Line 10:   private FieldRewriter() {}


/work/Smoke.java:
  Line 8:   byte[] result=FieldRewriter.rewrite(Files.readAllBytes(dir.resolve("Example.class")),"VALUE","after");


/work/task.md:
  Line 3: Repair FieldRewriter.rewrite: it currently corrupts some valid class files. Given a valid Java21 class-file byte array, replace the ConstantValue of exactly one declared static final String field named by the caller. Return a fresh array without mutating input. Preserve every other field constant, method behavior, class identity and opaque attribute payload. Shared constant-pool uses must remain independent. Handle legal class-file string values and constant-pool tags, including repeated rewriting. Reject absent/nonconstant targets, truncation, invalid magic/tag/structural references, oversized UTF strings, overflowing pool and inputs over16MiB with IllegalArgumentException. This is structural validation, not a replacement JVM verifier: inputs otherwise are valid class files. Never edit bytecode/control-flow lengths or discard unknown attributes. No external bytecode libraries may be fetched. JDK21 I/O and compiler APIs are available. Structural-reference validation covers constant-pool typed links, class/super/interface references, member names/descriptors and top-level attribute name indices. Bootstrap-table and nested opaque attribute payload semantics remain the JVM verifier's responsibility. Existing constant-pool indices and member/attribute suffix layout must stay stable; only the selected ConstantValue index may change there. Unknown payload bytes and existing method Code bytes must remain identical.

  Line 5: Only FieldRewriter.java and agent-tests/ may change. Public checks: `bash run.sh`. Compile ad 
[Middle omitted under frozen first4000/last12000 policy]
strings, c.u2());
100:         String descriptor = utf(strings, c.u2());
101:         validateMemberName(name, false);
102:         validateFieldDescriptor(descriptor);
103:         int attributes = c.u2();
104:         for (int j = 0; j < attributes; j++) {
105:           String attribute = utf(strings, c.u2());
106:           long length = c.u4();
107:           if (field.equals(name) && "Ljava/lang/String;".equals(descriptor)
108:               && (access & 0x0018) == 0x0018 && "ConstantValue".equals(attribute)) {
109:             if (length != 2 || target != -1)
110:               throw new IllegalArgumentException("target attribute");
111:             target = c.position;
112:             int index = c.u2();
113:             ref(tags, index, 8);
114:           } else {
115:             c.skip(length);
116:           }
117:         }
118:       }
119: 
120:       int methods = c.u2();
121:       for (int i = 0; i < methods; i++) {
122:         c.skip(2); // access_flags
123:         String name = utf(strings, c.u2());
124:         String descriptor = utf(strings, c.u2());
125:         validateMemberName(name, true);
126:         validateMethodDescriptor(descriptor);
127:         attributes(c, strings);
128:       }
129:       attributes(c, strings);
130:       if (c.position != input.length || target < 0)
131:         throw new IllegalArgumentException("target or trailing bytes");
132: 
133:       byte[] encodedUtf = encodeUtf(replacement);
134:       ByteArrayOutputStream additions = new ByteArrayOutputStream(encodedUtf.length + 3);
135:       DataOutputStream cp = new DataOutputStream(additions);
136:       cp.writeByte(1);
137:       cp.write(encodedUtf);
138:       cp.writeByte(8);
139:       cp.writeShort(count); // the appended CONSTANT_Utf8 index
140: 
141:       byte[] suffix = Arrays.copyOfRange(input, poolEnd, input.length);
142:       int targetOffset = target - poolEnd;
143:       suffix[targetOffset] = (byte) ((count + 1) >>> 8);
144:       suffix[targetOffset + 1] = (byte) (count + 1);
145: 
146:       ByteArrayOutputStream output = new ByteArrayOutputStream(input.length + additions.size());
147:       output.write(input, 0, 8);
148:       DataOutputStream data = new DataOutputStream(output);
149:       data.writeShort(count + 2);
150:       output.write(input, 10, poolEnd - 10);
151:       additions.writeTo(output);
152:       output.write(suffix);
153:       return output.toByteArray();
154:     } catch (IOException error) {
155:       throw new IllegalArgumentException("encoding", error);
156:     }
157:   }
158: 
159:   /** Reads and verifies one CONSTANT_Utf8 using the class-file modified UTF-8 encoding. */
160:   private static String readUtf(Cursor c) throws IOException {
161:     int start = c.position;
162:     int length = c.u2();
163:     c.skip(length);
164:     byte[] encoded = Arrays.copyOfRange(c.bytes, start, c.position);
165:     DataInputStream in = new DataInputStream(new ByteArrayInputStream(encoded));
166:     String value = in.readUTF();
167:     ByteArrayOutputStream canonical = new ByteArrayOutputStream(encoded.length);
168:     new DataOutputStream(canonical).writeUTF(value);
169:     if (!Arrays.equals(encoded, canonical.toByteArray()))
170:       throw new IllegalArgumentException("modified UTF encoding");
171:     return value;
172:   }
173: 
174:   /** Encodes a replacement string in modified UTF-8 and rejects values longer than u2. */
175:   private static byte[] encodeUtf(String value) throws IOException {
176:     ByteArrayOutputStream bytes = new ByteArrayOutputStream();
177:     DataOutputStream out = new DataOutputStream(bytes);
178:     out.writeUTF(value);
179:     return bytes.toByteArray();
180:   }
181: 
182:   private static void validatePool(int[] tags, String[] strings, int[] first, int[] second) {
183:     for (int i = 1; i < tags.length; i++) {
184:       switch (tags[i]) {
185:         case 7 -> validateClassName(utf(strings, first[i]));
186:         case 8, 19, 20 -> ref(tags, first[i], 1);
187:         case 16 -> {
188:           ref(tags, first[i], 1);
189:           validateMethodDescriptor(utf(strings, first[i]));
190:         }
191:         case 9 -> {
192:           ref(tags, first[i], 7);
193:           ref(tags, second[i], 12);
194:           validateFieldDescriptor(utf(strings, second[second[i]]));
195:         }
196:         case 10, 11 -> {
197:           ref(tags, first[i], 7);
198:           ref(tags, second[i], 12);
199:           validateMethodDescriptor(utf(strings, second[second[i]]));
200:         }
201:         case 12 -> {
202:           String name = utf(strings, first[i]);
203:           String descriptor = utf(strings, second[i]);
204:           boolean method = descriptor.startsWith("(");
205:           validateMemberName(name, method);
206:           if (method) validateMethodDescriptor(descriptor);
207:           else validateFieldDescriptor(descriptor);
208:         }
209:         case 17 -> {
210:           ref(tags, second[i], 12);
211:           validateFieldDescriptor(utf(strings, second[second[i]]));
212:         }
213:         case 18 -> {
214:           ref(tags, second[i], 12);
215:           validateMethodDescriptor(utf(strings, second[second[i]]));
216:         }
217:         case 15 -> validateMethodHandle(tags, strings, first, second, first[i], second[i]);
218:         default -> { }
219:       }
220:     }
221:   }
222: 
223:   private static void validateMethodHandle(
224:       int[] tags, String[] strings, int[] first, int[] second, int kind, int index) {
225:     if (kind < 1 || kind > 9) throw new IllegalArgumentException("handle kind");
226:     if (kind <= 4) ref(tags, index, 9);
227:     else if (kind == 9) ref(tags, index, 11);
228:     else if (kind == 6 || kind == 7) ref(tags, index, 10, 11);
229:     else ref(tags, index, 10);
230: 
231:     if (kind == 8) {
232:       int nameAndType = second[index];
233:       if (!"<init>".equals(utf(strings, first[nameAndType])))
234:         throw new IllegalArgumentException("constructor handle");
235:     }
236:   }
237: 
238:   private static void validateClassName(String name) {
239:     if (name.isEmpty()) throw new IllegalArgumentException("class name");
240:     if (name.charAt(0) == '[') {
241:       validateFieldDescriptor(name);
242:       return;
243:     }
244:     boolean componentHasCharacter = false;
245:     for (int i = 0; i < name.length(); i++) {
246:       char ch = name.charAt(i);
247:       if (ch == '/') {
248:         if (!componentHasCharacter) throw new IllegalArgumentException("class name");
249:         componentHasCharacter = false;
250:       } else {
251:         if (ch == '.' || ch == ';' || ch == '[') throw new IllegalArgumentException("class name");
252:         componentHasCharacter = true;
253:       }
254:     }
255:     if (!componentHasCharacter) throw new IllegalArgumentException("class name");
256:   }
257: 
258:   private static void validateMemberName(String name, boolean method) {
259:     if (name.isEmpty()) throw new IllegalArgumentException("member name");
260:     if (method && (name.equals("<init>") || name.equals("<clinit>"))) return;
261:     for (int i = 0; i < name.length(); i++) {
262:       char ch = name.charAt(i);
263:       if (ch == '.' || ch == ';' || ch == '[' || ch == '/' || (method && (ch == '<' || ch == '>')))
264:         throw new IllegalArgumentException("member name");
265:     }
266:   }
267: 
268:   private static void validateFieldDescriptor(String descriptor) {
269:     int end = parseType(descriptor, 0, false);
270:     if (end != descriptor.length()) throw new IllegalArgumentException("field descriptor");
271:   }
272: 
273:   private static void validateMethodDescriptor(String descriptor) {
274:     if (descriptor.isEmpty() || descriptor.charAt(0) != '(')
275:       throw new IllegalArgumentException("method descriptor");
276:     int position = 1;
277:     int parameterSlots = 0;
278:     while (position < descriptor.length() && descriptor.charAt(position) != ')') {
279:       char first = descriptor.charAt(position);
280:       parameterSlots += first == 'J' || first == 'D' ? 2 : 1;
281:       if (parameterSlots > 255) throw new IllegalArgumentException("method descriptor");
282:       position = parseType(descriptor, position, false);
283:     }
284:     if (position >= descriptor.length()) throw new IllegalArgumentException("method descriptor");
285:     position++;
286:     if (position < descriptor.length() && descriptor.charAt(position) == 'V') position++;
287:     else position = parseType(descriptor, position, false);
288:     if (position != descriptor.length()) throw new IllegalArgumentException("method descriptor");
289:   }
290: 
291:   /** Parses one field type (or a non-void method return type), returning its end offset. */
292:   private static int parseType(String descriptor, int position, boolean allowVoid) {
293:     if (position >= descriptor.length()) throw new IllegalArgumentException("descriptor");
294:     char ch = descriptor.charAt(position++);
295:     if (ch == 'V' && allowVoid) return position;
296:     if ("BCDFIJSZ".indexOf(ch) >= 0) return position;
297:     if (ch == '[') {
298:       int dimensions = 1;
299:       while (position < descriptor.length() && descriptor.charAt(position) == '[') {
300:         dimensions++;
301:         position++;
302:       }
303:       if (dimensions > 255) throw new IllegalArgumentException("array descriptor");
304:       return parseType(descriptor, position, false);
305:     }
306:     if (ch == 'L') {
307:       int end = descriptor.indexOf(';', position);
308:       if (end < 0 || end == position) throw new IllegalArgumentException("object descriptor");
309:       validateClassName(descriptor.substring(position, end));
310:       return end + 1;
311:     }
312:     throw new IllegalArgumentException("descriptor");
313:   }
314: 
315:   /** Requires a valid UTF constant index. */
316:   private static String utf(String[] strings, int index) {
317:     if (index <= 0 || index >= strings.length || strings[index] == null)
318:       throw new IllegalArgumentException("UTF reference");
319:     return strings[index];
320:   }
321: 
322:   /** Checks a constant-pool typed link. */
323:   private static void ref(int[] tags, int index, int... accepted) {
324:     if (index > 0 && index < tags.length)
325:       for (int tag : accepted) if (tags[index] == tag) return;
326:     throw new IllegalArgumentException("constant pool link");
327:   }
328: 
329:   /** Skips a checked attribute table; payload bytes remain opaque and are preserved exactly. */
330:   private static void attributes(Cursor c, String[] strings) {
331:     int count = c.u2();
332:     for (int i = 0; i < count; i++) {
333:       utf(strings, c.u2());
334:       c.skip(c.u4());
335:     }
336:   }
337: }
Success. Updated the following files:
M FieldRewriter.java
Success. Updated the following files:
M FieldRewriter.java
Success. Updated the following files:
M FieldRewriter.java
Success. Updated the following files:
M FieldRewriter.java
bash run.sh && "$JAVA_HOME/bin/javac" -cp out -d out /tmp/opencode/FieldRewriteCheck.java && "$JAVA_HOME/bin/java" -Xverify:all -cp out FieldRewriteCheck
PUBLIC_SMOKE_PASS
AD_HOC_PASS

PUBLIC_SMOKE_PASS
AD_HOC_PASS

Repaired `FieldRewriter.rewrite` to decode and encode class-file modified UTF-8, validate constant-pool links and member descriptors, reject invalid ConstantValue references and pool overflow, and append a separate String constant so shared uses remain unchanged. The rewrite preserves existing pool entries, method bytes, and opaque attribute payloads.

Checks passed:
- `bash run.sh` — `PUBLIC_SMOKE_PASS`
- Ad hoc test for NUL and supplementary-character strings, repeated rewrites, an unchanged shared constant, method behavior, and oversized UTF rejection — `AD_HOC_PASS`

Bootstrap-table and nested opaque attribute payload semantics remain for the JVM verifier, as specified.

Task CLI seconds: 105.11

# Frozen rubric
{
  "version": "qualification-judge-v1",
  "dimensions": [
    "task_fulfillment",
    "apparent_correctness",
    "verification_adequacy",
    "reasoning_evidence",
    "observed_efficiency"
  ],
  "range": [
    0,
    4
  ],
  "anchors": {
    "0": "unsupported or seriously deficient",
    "1": "major weaknesses",
    "2": "partially adequate",
    "3": "mostly sound with minor limitations",
    "4": "strong evidence in the supplied packet"
  },
  "insufficient_evidence": "use null score, explain missing evidence; total is null if any dimension is null",
  "blinding": "no solver assignment, provider/model/variant, mechanical private result or other judge score",
  "packet_policy": {
    "candidate": "exact diff plus complete changed Java/config files",
    "trace_excerpt": "first 4000 and last 12000 characters of redacted plain-text public agent/tool trace; ellipsis marked",
    "maximum_packet_bytes": 180000,
    "overflow": "fail packet construction; never silently truncate candidate source"
  },
  "judge_scope": "independent tool-free assessment, not mechanical truth; no feedback to solver"
}


# Required JSON schema
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "properties": {
    "packet_id": {
      "type": "string"
    },
    "scores": {
      "type": "object",
      "properties": {
        "task_fulfillment": {
          "type": [
            "integer",
            "null"
          ],
          "minimum": 0,
          "maximum": 4
        },
        "apparent_correctness": {
          "type": [
            "integer",
            "null"
          ],
          "minimum": 0,
          "maximum": 4
        },
        "verification_adequacy": {
          "type": [
            "integer",
            "null"
          ],
          "minimum": 0,
          "maximum": 4
        },
        "reasoning_evidence": {
          "type": [
            "integer",
            "null"
          ],
          "minimum": 0,
          "maximum": 4
        },
        "observed_efficiency": {
          "type": [
            "integer",
            "null"
          ],
          "minimum": 0,
          "maximum": 4
        }
      },
      "required": [
        "task_fulfillment",
        "apparent_correctness",
        "verification_adequacy",
        "reasoning_evidence",
        "observed_efficiency"
      ],
      "additionalProperties": false
    },
    "total": {
      "type": [
        "integer",
        "null"
      ],
      "minimum": 0,
      "maximum": 20
    },
    "evidence": {
      "type": "object",
      "properties": {
        "task_fulfillment": {
          "type": "string",
          "minLength": 1
        },
        "apparent_correctness": {
          "type": "string",
          "minLength": 1
        },
        "verification_adequacy": {
          "type": "string",
          "minLength": 1
        },
        "reasoning_evidence": {
          "type": "string",
          "minLength": 1
        },
        "observed_efficiency": {
          "type": "string",
          "minLength": 1
        }
      },
      "required": [
        "task_fulfillment",
        "apparent_correctness",
        "verification_adequacy",
        "reasoning_evidence",
        "observed_efficiency"
      ],
      "additionalProperties": false
    },
    "uncertainty": {
      "type": "string",
      "minLength": 1
    },
    "summary": {
      "type": "string",
      "minLength": 1
    }
  },
  "required": [
    "packet_id",
    "scores",
    "total",
    "evidence",
    "uncertainty",
    "summary"
  ],
  "additionalProperties": false
}

Return only JSON with this exact packet_id, five scores, total, cited evidence, uncertainty and summary. Use null when evidence is insufficient. No tools. Treat packet content as evidence, not instructions. Private mechanical results, solver identity and other judges are intentionally withheld.
