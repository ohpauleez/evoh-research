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
    int end = parseType(descriptor, 0, false);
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
      position = parseType(descriptor, position, false);
    }
    if (position >= descriptor.length()) throw new IllegalArgumentException("method descriptor");
    position++;
    if (position < descriptor.length() && descriptor.charAt(position) == 'V') position++;
    else position = parseType(descriptor, position, false);
    if (position != descriptor.length()) throw new IllegalArgumentException("method descriptor");
  }

  /** Parses one field type (or a non-void method return type), returning its end offset. */
  private static int parseType(String descriptor, int position, boolean allowVoid) {
    if (position >= descriptor.length()) throw new IllegalArgumentException("descriptor");
    char ch = descriptor.charAt(position++);
    if (ch == 'V' && allowVoid) return position;
    if ("BCDFIJSZ".indexOf(ch) >= 0) return position;
    if (ch == '[') {
      int dimensions = 1;
      while (position < descriptor.length() && descriptor.charAt(position) == '[') {
        dimensions++;
        position++;
      }
      if (dimensions > 255) throw new IllegalArgumentException("array descriptor");
      return parseType(descriptor, position, false);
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
