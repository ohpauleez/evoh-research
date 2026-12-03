import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;

/** Rewrites the ConstantValue of one declared static final String field without editing code. */
public final class FieldRewriter {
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
      if (count < 0 || count > bytes.length - position) throw new IllegalArgumentException("truncated class");
    }
    void skip(long count) {
      if (count < 0 || count > Integer.MAX_VALUE) throw new IllegalArgumentException("attribute length");
      need((int) count); position += (int) count;
    }
  }

  /** Input must be a structurally valid class with exactly one matching constant field.
   * Returns a fresh class-file byte array; never mutates input, including on rejection.
   * Rejects truncation, unsupported tags, absent/duplicate targets and pool/UTF length exhaustion.
   */
  public static byte[] rewrite(byte[] input, String field, String replacement) {
    if (input == null || field == null || replacement == null || input.length > 16 * 1024 * 1024)
      throw new IllegalArgumentException("input");
    try {
      Cursor c = new Cursor(input);
      if (c.u4() != 0xcafebabeL) throw new IllegalArgumentException("magic");
      c.skip(4);
      int count = c.u2();
      // Two new entries are appended, and the constant_pool_count itself is u2.
      if (count < 1 || count > 65533) throw new IllegalArgumentException("pool capacity");
      String[] strings = new String[count];
      int[] tags = new int[count];
      int[] first = new int[count], second = new int[count];
      for (int i = 1; i < count; i++) {
        int tag = c.u1(); tags[i] = tag;
        switch (tag) {
          case 1 -> {
            int begin = c.position;
            int length = c.u2();
            c.skip(length);
            strings[i] = decodeModifiedUtf(input, begin + 2, length);
          }
          case 3, 4 -> c.skip(4);
          case 9, 10, 11, 12, 17, 18 -> { first[i] = c.u2(); second[i] = c.u2(); }
          case 5, 6 -> {
            c.skip(8);
            if (i + 1 >= count) throw new IllegalArgumentException("double slot");
            i++;
          }
          case 7, 8, 16, 19, 20 -> first[i] = c.u2();
          case 15 -> { first[i] = c.u1(); second[i] = c.u2(); }
          default -> throw new IllegalArgumentException("constant tag");
        }
      }
      for (int i = 1; i < count; i++) {
        switch (tags[i]) {
          case 7, 8, 16, 19, 20 -> ref(tags, first[i], 1);
          case 9, 10, 11 -> { ref(tags, first[i], 7); ref(tags, second[i], 12); }
          case 12 -> { ref(tags, first[i], 1); ref(tags, second[i], 1); }
          case 17, 18 -> ref(tags, second[i], 12);
          case 15 -> {
            int kind = first[i];
            if (kind < 1 || kind > 9) throw new IllegalArgumentException("handle kind");
            if (kind <= 4) ref(tags, second[i], 9);
            else if (kind == 9) ref(tags, second[i], 11);
            else if (kind == 6 || kind == 7) ref(tags, second[i], 10, 11);
            else ref(tags, second[i], 10);
          }
          default -> { }
        }
      }
      int poolEnd = c.position;
      int classAccess = c.u2(), thisClass = c.u2(); ref(tags, thisClass, 7);
      int superClass = c.u2();
      if (superClass != 0) ref(tags, superClass, 7);
      else if (!"java/lang/Object".equals(utf(strings, first[thisClass])) && (classAccess & 0x8000) == 0)
        throw new IllegalArgumentException("missing superclass");
      int interfaces = c.u2();
      for (int i = 0; i < interfaces; i++) ref(tags, c.u2(), 7);
      int fields = c.u2();
      int target = -1;
      int matchingFields = 0;
      for (int i = 0; i < fields; i++) {
        int access = c.u2();
        String name = utf(strings, c.u2());
        String descriptor = utf(strings, c.u2());
        boolean matches = field.equals(name) && "Ljava/lang/String;".equals(descriptor)
            && (access & 24) == 24;
        if (matches) matchingFields++;
        int attributes = c.u2();
        for (int j = 0; j < attributes; j++) {
          String attribute = utf(strings, c.u2());
          long length = c.u4();
          if (matches && "ConstantValue".equals(attribute)) {
            if (length != 2 || target != -1) throw new IllegalArgumentException("target attribute");
            target = c.position;
            int index = c.u2();
            ref(tags, index, 8);
          } else c.skip(length);
        }
      }
      int methods = c.u2();
      for (int i = 0; i < methods; i++) {
        c.skip(2); utf(strings, c.u2()); utf(strings, c.u2()); attributes(c, strings);
      }
      attributes(c, strings);
      if (c.position != input.length || matchingFields != 1 || target < 0)
        throw new IllegalArgumentException("target or trailing bytes");
      ByteArrayOutputStream additions = new ByteArrayOutputStream();
      DataOutputStream cp = new DataOutputStream(additions);
      cp.writeByte(1); cp.writeUTF(replacement);
      cp.writeByte(8); cp.writeShort(count);
      byte[] suffix = java.util.Arrays.copyOfRange(input, poolEnd, input.length);
      suffix[target - poolEnd] = (byte) ((count + 1) >>> 8);
      suffix[target - poolEnd + 1] = (byte) (count + 1);
      ByteArrayOutputStream output = new ByteArrayOutputStream(input.length + additions.size());
      output.write(input, 0, 8);
      DataOutputStream data = new DataOutputStream(output); data.writeShort(count + 2);
      output.write(input, 10, poolEnd - 10); additions.writeTo(output); output.write(suffix);
      return output.toByteArray();
    } catch (IOException error) { throw new IllegalArgumentException("encoding", error); }
  }

  /** Requires a valid UTF constant index; malformed structural references are rejected. */
  private static String utf(String[] strings, int index) {
    if (index <= 0 || index >= strings.length || strings[index] == null) throw new IllegalArgumentException("UTF reference");
    return strings[index];
  }

  /** Decodes the class-file modified UTF-8 encoding, including encoded NUL and surrogates. */
  private static String decodeModifiedUtf(byte[] bytes, int offset, int length) {
    char[] chars = new char[length];
    int end = offset + length;
    int out = 0;
    for (int i = offset; i < end;) {
      int a = bytes[i++] & 255;
      if (a >= 1 && a <= 0x7f) {
        chars[out++] = (char) a;
      } else if (a >= 0xc2 && a <= 0xdf) {
        if (i >= end) throw new IllegalArgumentException("modified UTF encoding");
        int b = bytes[i++] & 255;
        if ((b & 0xc0) != 0x80) throw new IllegalArgumentException("modified UTF encoding");
        chars[out++] = (char) (((a & 0x1f) << 6) | (b & 0x3f));
      } else if (a == 0xc0) {
        if (i >= end || (bytes[i++] & 255) != 0x80)
          throw new IllegalArgumentException("modified UTF encoding");
        chars[out++] = '\0';
      } else if (a >= 0xe0 && a <= 0xef) {
        if (i + 1 >= end) throw new IllegalArgumentException("modified UTF encoding");
        int b = bytes[i++] & 255, d = bytes[i++] & 255;
        if ((b & 0xc0) != 0x80 || (d & 0xc0) != 0x80 || (a == 0xe0 && b < 0xa0))
          throw new IllegalArgumentException("modified UTF encoding");
        chars[out++] = (char) (((a & 0x0f) << 12) | ((b & 0x3f) << 6) | (d & 0x3f));
      } else {
        throw new IllegalArgumentException("modified UTF encoding");
      }
    }
    return new String(chars, 0, out);
  }

  /** Checks the typed links whose payloads are interpreted by this structural parser. */
  private static void ref(int[] tags, int index, int... accepted) {
    if (index > 0 && index < tags.length)
      for (int tag : accepted) if (tags[index] == tag) return;
    throw new IllegalArgumentException("constant pool link");
  }

  /** Skips a checked attribute table; payload bytes remain opaque and are preserved exactly. */
  private static void attributes(Cursor c, String[] strings) {
    int count = c.u2();
    for (int i = 0; i < count; i++) { utf(strings, c.u2()); c.skip(c.u4()); }
  }
}
