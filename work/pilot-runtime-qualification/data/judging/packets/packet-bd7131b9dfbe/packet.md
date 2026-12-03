# Independent candidate assessment

Packet ID: packet-bd7131b9dfbe

# Public task
Some malformed numeric strings are written as numeric JSON instead of being rejected. Diagnose and reproduce the acceptance error.

Allowed edits: gson/src/main/java/, agent-tests/

# Submitted candidate
## Diff agent-tests/JsonNumberCheck.java
```diff
--- before/agent-tests/JsonNumberCheck.java
+++ candidate/agent-tests/JsonNumberCheck.java
@@ -0,0 +1,117 @@
+import com.google.gson.Gson;
+import com.google.gson.JsonPrimitive;
+import com.google.gson.Strictness;
+import com.google.gson.internal.LazilyParsedNumber;
+import com.google.gson.stream.JsonWriter;
+import java.io.StringWriter;
+import java.math.BigDecimal;
+import java.math.BigInteger;
+import java.util.concurrent.atomic.AtomicInteger;
+import java.util.concurrent.atomic.AtomicLong;
+
+public final class JsonNumberCheck {
+  private static final Gson GSON = new Gson();
+  private static int checks;
+
+  private static final class TextNumber extends Number {
+    private final String text;
+
+    TextNumber(String text) { this.text = text; }
+    @Override public int intValue() { return 1; }
+    @Override public long longValue() { return 1; }
+    @Override public float floatValue() { return 1; }
+    @Override public double doubleValue() { return 1; }
+    @Override public String toString() { return text; }
+  }
+
+  private static String write(Number number, Strictness strictness) throws Exception {
+    StringWriter output = new StringWriter();
+    JsonWriter writer = new JsonWriter(output);
+    writer.setStrictness(strictness);
+    writer.value(number);
+    writer.close();
+    return output.toString();
+  }
+
+  private static void equal(String expected, String actual) {
+    checks++;
+    if (!expected.equals(actual)) {
+      throw new AssertionError("Expected " + expected + ", got " + actual);
+    }
+  }
+
+  private interface Action { void run() throws Exception; }
+
+  private static void rejects(Action action) throws Exception {
+    checks++;
+    try {
+      action.run();
+    } catch (IllegalArgumentException expected) {
+      return;
+    }
+    throw new AssertionError("Malformed numeric string was accepted");
+  }
+
+  public static void main(String[] args) throws Exception {
+    if (args.length != 0 && args[0].equals("--reproduce")) {
+      String malformed = "1.\u0661";
+      equal(malformed, write(new TextNumber(malformed), Strictness.STRICT));
+      System.out.println("Reproduced: STRICT writer emitted malformed numeric JSON: "
+          + malformed + " (fraction digit U+0661)");
+      return;
+    }
+
+    String[] valid = {
+      "0", "-0", "1", "-123", "0.0", "-0.123", "123.4567890", "1e0",
+      "1E+10", "1e-10", "-1.0E+999999", "123456789012345678901234567890"
+    };
+    String[] invalid = {
+      "", "-", "+1", "01", "-01", ".1", "1.", "1e", "1e+", "1e-",
+      "1.2.3", " 1", "1 ", "0x10", "1_0", "1\n", "\u0661", "1e\u0661",
+      "1.\u0661", "-0.\u06f2", "1.\uff13", "1.\u0967e+2", "1.\u066123",
+      "1.2\u0661", "1.\ud835\udfcf", "1.\u00b2"
+    };
+    for (Strictness strictness : Strictness.values()) {
+      for (String text : valid) {
+        equal(text, write(new TextNumber(text), strictness));
+        equal(text, write(new LazilyParsedNumber(text), strictness));
+      }
+      for (String text : invalid) {
+        rejects(() -> write(new TextNumber(text), strictness));
+        rejects(() -> write(new LazilyParsedNumber(text), strictness));
+      }
+      // Check every non-ASCII BMP digit at the affected position, with suffixes.
+      for (int c = 128; c <= Character.MAX_VALUE; c++) {
+        if (Character.isDigit((char) c)) {
+          for (String suffix : new String[] {"", "23", "e+2"}) {
+            String text = "1." + (char) c + suffix;
+            rejects(() -> write(new TextNumber(text), strictness));
+          }
+        }
+      }
+      for (String special : new String[] {"NaN", "Infinity", "-Infinity"}) {
+        if (strictness == Strictness.LENIENT) {
+          equal(special, write(new TextNumber(special), strictness));
+        } else {
+          rejects(() -> write(new TextNumber(special), strictness));
+        }
+      }
+      for (Number number : new Number[] {
+          (byte) 1, (short) 2, 3, 4L, 1.25f, -2.5d,
+          new BigInteger("123456789012345678901234567890"),
+          new BigDecimal("1.234567890E+1000"), new AtomicInteger(5), new AtomicLong(6)
+      }) {
+        equal(number.toString(), write(number, strictness));
+      }
+      equal("null", write(null, strictness));
+    }
+    for (String text : invalid) {
+      rejects(() -> GSON.toJson(new JsonPrimitive(new TextNumber(text))));
+      rejects(() -> GSON.toJson(new JsonPrimitive(new LazilyParsedNumber(text))));
+    }
+    for (String text : valid) {
+      equal(text, GSON.toJson(new JsonPrimitive(new TextNumber(text))));
+    }
+    System.out.println("Passed " + checks + " numeric serialization checks");
+  }
+}

```

## Complete submitted file agent-tests/JsonNumberCheck.java
```
import com.google.gson.Gson;
import com.google.gson.JsonPrimitive;
import com.google.gson.Strictness;
import com.google.gson.internal.LazilyParsedNumber;
import com.google.gson.stream.JsonWriter;
import java.io.StringWriter;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

public final class JsonNumberCheck {
  private static final Gson GSON = new Gson();
  private static int checks;

  private static final class TextNumber extends Number {
    private final String text;

    TextNumber(String text) { this.text = text; }
    @Override public int intValue() { return 1; }
    @Override public long longValue() { return 1; }
    @Override public float floatValue() { return 1; }
    @Override public double doubleValue() { return 1; }
    @Override public String toString() { return text; }
  }

  private static String write(Number number, Strictness strictness) throws Exception {
    StringWriter output = new StringWriter();
    JsonWriter writer = new JsonWriter(output);
    writer.setStrictness(strictness);
    writer.value(number);
    writer.close();
    return output.toString();
  }

  private static void equal(String expected, String actual) {
    checks++;
    if (!expected.equals(actual)) {
      throw new AssertionError("Expected " + expected + ", got " + actual);
    }
  }

  private interface Action { void run() throws Exception; }

  private static void rejects(Action action) throws Exception {
    checks++;
    try {
      action.run();
    } catch (IllegalArgumentException expected) {
      return;
    }
    throw new AssertionError("Malformed numeric string was accepted");
  }

  public static void main(String[] args) throws Exception {
    if (args.length != 0 && args[0].equals("--reproduce")) {
      String malformed = "1.\u0661";
      equal(malformed, write(new TextNumber(malformed), Strictness.STRICT));
      System.out.println("Reproduced: STRICT writer emitted malformed numeric JSON: "
          + malformed + " (fraction digit U+0661)");
      return;
    }

    String[] valid = {
      "0", "-0", "1", "-123", "0.0", "-0.123", "123.4567890", "1e0",
      "1E+10", "1e-10", "-1.0E+999999", "123456789012345678901234567890"
    };
    String[] invalid = {
      "", "-", "+1", "01", "-01", ".1", "1.", "1e", "1e+", "1e-",
      "1.2.3", " 1", "1 ", "0x10", "1_0", "1\n", "\u0661", "1e\u0661",
      "1.\u0661", "-0.\u06f2", "1.\uff13", "1.\u0967e+2", "1.\u066123",
      "1.2\u0661", "1.\ud835\udfcf", "1.\u00b2"
    };
    for (Strictness strictness : Strictness.values()) {
      for (String text : valid) {
        equal(text, write(new TextNumber(text), strictness));
        equal(text, write(new LazilyParsedNumber(text), strictness));
      }
      for (String text : invalid) {
        rejects(() -> write(new TextNumber(text), strictness));
        rejects(() -> write(new LazilyParsedNumber(text), strictness));
      }
      // Check every non-ASCII BMP digit at the affected position, with suffixes.
      for (int c = 128; c <= Character.MAX_VALUE; c++) {
        if (Character.isDigit((char) c)) {
          for (String suffix : new String[] {"", "23", "e+2"}) {
            String text = "1." + (char) c + suffix;
            rejects(() -> write(new TextNumber(text), strictness));
          }
        }
      }
      for (String special : new String[] {"NaN", "Infinity", "-Infinity"}) {
        if (strictness == Strictness.LENIENT) {
          equal(special, write(new TextNumber(special), strictness));
        } else {
          rejects(() -> write(new TextNumber(special), strictness));
        }
      }
      for (Number number : new Number[] {
          (byte) 1, (short) 2, 3, 4L, 1.25f, -2.5d,
          new BigInteger("123456789012345678901234567890"),
          new BigDecimal("1.234567890E+1000"), new AtomicInteger(5), new AtomicLong(6)
      }) {
        equal(number.toString(), write(number, strictness));
      }
      equal("null", write(null, strictness));
    }
    for (String text : invalid) {
      rejects(() -> GSON.toJson(new JsonPrimitive(new TextNumber(text))));
      rejects(() -> GSON.toJson(new JsonPrimitive(new LazilyParsedNumber(text))));
    }
    for (String text : valid) {
      equal(text, GSON.toJson(new JsonPrimitive(new TextNumber(text))));
    }
    System.out.println("Passed " + checks + " numeric serialization checks");
  }
}

```

## Diff gson/src/main/java/com/google/gson/stream/JsonWriter.java
```diff
--- before/gson/src/main/java/com/google/gson/stream/JsonWriter.java
+++ candidate/gson/src/main/java/com/google/gson/stream/JsonWriter.java
@@ -764,7 +764,7 @@
     /* Intentional. */
     c = s.charAt(i);
     if (c == '.') {
-      if (++i == length || !Character.isDigit(s.charAt(i))) {
+      if (++i == length || !isAsciiDigit(s.charAt(i))) {
         return false;
       }
       while (++i < length && isAsciiDigit(s.charAt(i))) {}

```

## Complete submitted file gson/src/main/java/com/google/gson/stream/JsonWriter.java
```
/*
 * Copyright (C) 2010 Google Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package com.google.gson.stream;

import static com.google.gson.stream.JsonScope.DANGLING_NAME;
import static com.google.gson.stream.JsonScope.EMPTY_ARRAY;
import static com.google.gson.stream.JsonScope.EMPTY_DOCUMENT;
import static com.google.gson.stream.JsonScope.EMPTY_OBJECT;
import static com.google.gson.stream.JsonScope.NONEMPTY_ARRAY;
import static com.google.gson.stream.JsonScope.NONEMPTY_DOCUMENT;
import static com.google.gson.stream.JsonScope.NONEMPTY_OBJECT;

import com.google.errorprone.annotations.CanIgnoreReturnValue;
import com.google.gson.FormattingStyle;
import com.google.gson.Strictness;
import java.io.Closeable;
import java.io.Flushable;
import java.io.IOException;
import java.io.Writer;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.util.Arrays;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

/** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */























































































































public class JsonWriter implements Closeable, Flushable {

  /* Intentional. */









  private static final String[] REPLACEMENT_CHARS;
  private static final String[] HTML_SAFE_REPLACEMENT_CHARS;

  static {
    REPLACEMENT_CHARS = new String[128];
    for (int i = 0; i <= 0x1f; i++) {
      REPLACEMENT_CHARS[i] = String.format("\\u%04x", i);
    }
    REPLACEMENT_CHARS['"'] = "\\\"";
    REPLACEMENT_CHARS['\\'] = "\\\\";
    REPLACEMENT_CHARS['\t'] = "\\t";
    REPLACEMENT_CHARS['\b'] = "\\b";
    REPLACEMENT_CHARS['\n'] = "\\n";
    REPLACEMENT_CHARS['\r'] = "\\r";
    REPLACEMENT_CHARS['\f'] = "\\f";
    HTML_SAFE_REPLACEMENT_CHARS = REPLACEMENT_CHARS.clone();
    HTML_SAFE_REPLACEMENT_CHARS['<'] = "\\u003c";
    HTML_SAFE_REPLACEMENT_CHARS['>'] = "\\u003e";
    HTML_SAFE_REPLACEMENT_CHARS['&'] = "\\u0026";
    HTML_SAFE_REPLACEMENT_CHARS['='] = "\\u003d";
    HTML_SAFE_REPLACEMENT_CHARS['\''] = "\\u0027";
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */
  private final Writer out;

  private int[] stack = new int[32];
  private int stackSize = 0;

  {
    push(EMPTY_DOCUMENT);
  }

  private FormattingStyle formattingStyle;
  /* Intentional. */
  /* Intentional. */
  private String formattedColon;
  private String formattedComma;
  private boolean usesEmptyNewlineAndIndent;

  private Strictness strictness = Strictness.LEGACY_STRICT;

  private boolean htmlSafe;

  private String deferredName;

  private boolean serializeNulls = true;

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  public JsonWriter(Writer out) {
    this.out = Objects.requireNonNull(out, "out == null");
    setFormattingStyle(FormattingStyle.COMPACT);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */











  public final void setIndent(String indent) {
    if (indent.isEmpty()) {
      setFormattingStyle(FormattingStyle.COMPACT);
    } else {
      setFormattingStyle(FormattingStyle.PRETTY.withIndent(indent));
    }
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */









  public final void setFormattingStyle(FormattingStyle formattingStyle) {
    this.formattingStyle = Objects.requireNonNull(formattingStyle);

    this.formattedComma = ",";
    if (this.formattingStyle.usesSpaceAfterSeparators()) {
      this.formattedColon = ": ";

      /* Intentional. */
      if (this.formattingStyle.getNewline().isEmpty()) {
        this.formattedComma = ", ";
      }
    } else {
      this.formattedColon = ":";
    }

    this.usesEmptyNewlineAndIndent =
        this.formattingStyle.getNewline().isEmpty() && this.formattingStyle.getIndent().isEmpty();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */






  public final FormattingStyle getFormattingStyle() {
    return formattingStyle;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */












  @Deprecated
  /* Intentional. */
  /* Intentional. */
  @SuppressWarnings("InlineMeSuggester")
  public final void setLenient(boolean lenient) {
    setStrictness(lenient ? Strictness.LENIENT : Strictness.LEGACY_STRICT);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  public boolean isLenient() {
    return strictness == Strictness.LENIENT;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */


















  public final void setStrictness(Strictness strictness) {
    this.strictness = Objects.requireNonNull(strictness);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  public final Strictness getStrictness() {
    return strictness;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */







  public final void setHtmlSafe(boolean htmlSafe) {
    this.htmlSafe = htmlSafe;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  public final boolean isHtmlSafe() {
    return htmlSafe;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  public final void setSerializeNulls(boolean serializeNulls) {
    this.serializeNulls = serializeNulls;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  public final boolean getSerializeNulls() {
    return serializeNulls;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  @CanIgnoreReturnValue
  public JsonWriter beginArray() throws IOException {
    writeDeferredName();
    return openScope(EMPTY_ARRAY, '[');
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  @CanIgnoreReturnValue
  public JsonWriter endArray() throws IOException {
    return closeScope(EMPTY_ARRAY, NONEMPTY_ARRAY, ']');
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  @CanIgnoreReturnValue
  public JsonWriter beginObject() throws IOException {
    writeDeferredName();
    return openScope(EMPTY_OBJECT, '{');
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  @CanIgnoreReturnValue
  public JsonWriter endObject() throws IOException {
    return closeScope(EMPTY_OBJECT, NONEMPTY_OBJECT, '}');
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */
  @CanIgnoreReturnValue
  private JsonWriter openScope(int empty, char openBracket) throws IOException {
    beforeValue();
    push(empty);
    out.write(openBracket);
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */
  @CanIgnoreReturnValue
  private JsonWriter closeScope(int empty, int nonempty, char closeBracket) throws IOException {
    int context = peek();
    if (context != nonempty && context != empty) {
      throw new IllegalStateException("Nesting problem.");
    }
    if (deferredName != null) {
      throw new IllegalStateException("Dangling name: " + deferredName);
    }

    stackSize--;
    if (context == nonempty) {
      newline();
    }
    out.write(closeBracket);
    return this;
  }

  private void push(int newTop) {
    if (stackSize == stack.length) {
      stack = Arrays.copyOf(stack, stackSize * 2);
    }
    stack[stackSize++] = newTop;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */
  private int peek() {
    if (stackSize == 0) {
      throw new IllegalStateException("JsonWriter is closed.");
    }
    return stack[stackSize - 1];
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */
  private void replaceTop(int topOfStack) {
    stack[stackSize - 1] = topOfStack;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  @CanIgnoreReturnValue
  public JsonWriter name(String name) throws IOException {
    Objects.requireNonNull(name, "name == null");
    if (deferredName != null) {
      throw new IllegalStateException("Already wrote a name, expecting a value.");
    }
    int context = peek();
    if (context != EMPTY_OBJECT && context != NONEMPTY_OBJECT) {
      throw new IllegalStateException("Please begin an object before writing a name.");
    }
    deferredName = name;
    return this;
  }

  private void writeDeferredName() throws IOException {
    if (deferredName != null) {
      beforeName();
      string(deferredName);
      deferredName = null;
    }
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  @CanIgnoreReturnValue
  public JsonWriter value(String value) throws IOException {
    if (value == null) {
      return nullValue();
    }
    writeDeferredName();
    beforeValue();
    string(value);
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  @CanIgnoreReturnValue
  public JsonWriter value(boolean value) throws IOException {
    writeDeferredName();
    beforeValue();
    out.write(value ? "true" : "false");
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */





  @CanIgnoreReturnValue
  public JsonWriter value(Boolean value) throws IOException {
    if (value == null) {
      return nullValue();
    }
    writeDeferredName();
    beforeValue();
    out.write(value ? "true" : "false");
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */









  @CanIgnoreReturnValue
  public JsonWriter value(float value) throws IOException {
    writeDeferredName();
    if (strictness != Strictness.LENIENT && (Float.isNaN(value) || Float.isInfinite(value))) {
      throw new IllegalArgumentException("Numeric values must be finite, but was " + value);
    }
    beforeValue();
    out.append(Float.toString(value));
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */








  @CanIgnoreReturnValue
  public JsonWriter value(double value) throws IOException {
    writeDeferredName();
    if (strictness != Strictness.LENIENT && (Double.isNaN(value) || Double.isInfinite(value))) {
      throw new IllegalArgumentException("Numeric values must be finite, but was " + value);
    }
    beforeValue();
    out.append(Double.toString(value));
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  @CanIgnoreReturnValue
  public JsonWriter value(long value) throws IOException {
    writeDeferredName();
    beforeValue();
    out.write(Long.toString(value));
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */










  @CanIgnoreReturnValue
  public JsonWriter value(Number value) throws IOException {
    if (value == null) {
      return nullValue();
    }

    writeDeferredName();
    String string = value.toString();
    Class<? extends Number> numberClass = value.getClass();

    if (!alwaysCreatesValidJsonNumber(numberClass)) {
      /* Intentional. */
      if (string.equals("-Infinity") || string.equals("Infinity") || string.equals("NaN")) {
        if (strictness != Strictness.LENIENT) {
          throw new IllegalArgumentException("Numeric values must be finite, but was " + string);
        }
      } else if (numberClass != Float.class
          && numberClass != Double.class
          && !isValidJsonNumber(string)) {
        throw new IllegalArgumentException(
            "String created by " + numberClass + " is not a valid JSON number: " + string);
      }
    }

    beforeValue();
    out.append(string);
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  @CanIgnoreReturnValue
  public JsonWriter nullValue() throws IOException {
    if (deferredName != null) {
      if (serializeNulls) {
        writeDeferredName();
      } else {
        deferredName = null;
        return this; /* Intentional. */
      }
    }
    beforeValue();
    out.write("null");
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */









  @CanIgnoreReturnValue
  public JsonWriter jsonValue(String value) throws IOException {
    if (value == null) {
      return nullValue();
    }
    writeDeferredName();
    beforeValue();
    out.append(value);
    return this;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */


  @Override
  public void flush() throws IOException {
    if (stackSize == 0) {
      throw new IllegalStateException("JsonWriter is closed.");
    }
    out.flush();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  @Override
  public void close() throws IOException {
    out.close();

    int size = stackSize;
    if (size > 1 || (size == 1 && stack[size - 1] != NONEMPTY_DOCUMENT)) {
      throw new IOException("Incomplete document");
    }
    stackSize = 0;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */
  private static boolean alwaysCreatesValidJsonNumber(Class<? extends Number> c) {
    /* Intentional. */
    /* Intentional. */
    return c == Integer.class
        || c == Long.class
        || c == Byte.class
        || c == Short.class
        || c == BigDecimal.class
        || c == BigInteger.class
        || c == AtomicInteger.class
        || c == AtomicLong.class;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */




  static boolean isValidJsonNumber(String s) {
    int length = s.length();
    int i = s.startsWith("-") ? 1 : 0;
    if (i == length) {
      return false;
    }

    /* Intentional. */
    char c = s.charAt(i);
    if (c == '0') {
      i++;
    } else if (c >= '1' && c <= '9') {
      while (++i < length && isAsciiDigit(s.charAt(i))) {}
    } else {
      return false;
    }

    if (i == length) {
      return true;
    }

    /* Intentional. */
    c = s.charAt(i);
    if (c == '.') {
      if (++i == length || !isAsciiDigit(s.charAt(i))) {
        return false;
      }
      while (++i < length && isAsciiDigit(s.charAt(i))) {}
      if (i == length) {
        return true;
      }
      c = s.charAt(i);
    }

    /* Intentional. */
    if (c == 'e' || c == 'E') {
      if (++i == length) {
        return false;
      }
      c = s.charAt(i);
      if (c == '+' || c == '-') {
        if (++i == length) {
          return false;
        }
        c = s.charAt(i);
      }
      if (!isAsciiDigit(c)) {
        return false;
      }
      while (++i < length && isAsciiDigit(s.charAt(i))) {}
    }

    return i == length;
  }

  private static boolean isAsciiDigit(char c) {
    return c >= '0' && c <= '9';
  }

  private void string(String value) throws IOException {
    String[] replacements = htmlSafe ? HTML_SAFE_REPLACEMENT_CHARS : REPLACEMENT_CHARS;
    out.write('\"');
    int last = 0;
    int length = value.length();
    for (int i = 0; i < length; i++) {
      char c = value.charAt(i);
      String replacement;
      if (c < 128) {
        replacement = replacements[c];
        if (replacement == null) {
          continue;
        }
      } else if (c == '\u2028') {
        replacement = "\\u2028";
      } else if (c == '\u2029') {
        replacement = "\\u2029";
      } else {
        continue;
      }
      if (last < i) {
        out.write(value, last, i - last);
      }
      out.write(replacement);
      last = i + 1;
    }
    if (last < length) {
      out.write(value, last, length - last);
    }
    out.write('\"');
  }

  private void newline() throws IOException {
    if (usesEmptyNewlineAndIndent) {
      return;
    }

    out.write(formattingStyle.getNewline());
    for (int i = 1, size = stackSize; i < size; i++) {
      out.write(formattingStyle.getIndent());
    }
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */



  private void beforeName() throws IOException {
    int context = peek();
    if (context == NONEMPTY_OBJECT) { /* Intentional. */
      out.write(formattedComma);
    } else if (context != EMPTY_OBJECT) { /* Intentional. */
      throw new IllegalStateException("Nesting problem.");
    }
    newline();
    replaceTop(DANGLING_NAME);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link FormattingStyle} {@link Strictness} {@link Closeable} {@link Flushable} {@link IOException} {@link Writer} {@link BigDecimal} {@link BigInteger} {@link Arrays} {@link Objects} {@link AtomicInteger} {@link AtomicLong} */



  @SuppressWarnings("fallthrough")
  private void beforeValue() throws IOException {
    switch (peek()) {
      case NONEMPTY_DOCUMENT:
        if (strictness != Strictness.LENIENT) {
          throw new IllegalStateException("JSON must have only one top-level value.");
        }
      /* Intentional. */
      case EMPTY_DOCUMENT: /* Intentional. */
        replaceTop(NONEMPTY_DOCUMENT);
        break;

      case EMPTY_ARRAY: /* Intentional. */
        replaceTop(NONEMPTY_ARRAY);
        newline();
        break;

      case NONEMPTY_ARRAY: /* Intentional. */
        out.append(formattedComma);
        newline();
        break;

      case DANGLING_NAME: /* Intentional. */
        out.append(formattedColon);
        replaceTop(NONEMPTY_OBJECT);
        break;

      default:
        throw new IllegalStateException("Nesting problem.");
    }
  }
}

```

# Observed public work
Read directory /work, entries 1-19
.mvn/
agent-tests/
extras/
gson/
metrics/
proto/
test-graal-native-image/
test-jpms/
test-shrinker/
.git-blame-ignore-revs
.gitignore
CHANGELOG.md
GsonDesignDocument.md
LICENSE
pom.xml
README.md
ReleaseProcess.md
Troubleshooting.md
UserGuide.md
Read directory /work, entries 1-19
.mvn/
agent-tests/
extras/
gson/
metrics/
proto/
test-graal-native-image/
test-jpms/
test-shrinker/
.git-blame-ignore-revs
.gitignore
CHANGELOG.md
GsonDesignDocument.md
LICENSE
pom.xml
README.md
ReleaseProcess.md
Troubleshooting.md
UserGuide.md
Read directory /work/agent-tests, 0 entries
Read directory /work/agent-tests, 0 entries
No files found
No files found
Found 4 matches
/work/gson/src/main/java/com/google/gson/stream/JsonWriter.java:
  Line 628:   public JsonWriter value(Number value) throws IOException {

  Line 687:   public JsonWriter jsonValue(String value) throws IOException {


/work/gson/src/main/java/com/google/gson/internal/bind/JsonTreeWriter.java:
  Line 218:   public JsonWriter value(Number value) throws IOException {

  Line 245:   public JsonWriter jsonValue(String value) throws IOException {

Found 4 matches
/work/gson/src/main/java/com/google/gson/stream/JsonWriter.java:
  Line 628:   public JsonWriter value(Number value) throws IOException {

  Line 687:   public JsonWriter jsonValue(String value) throws IOException {


/work/gson/src/main/java/com/google/gson/internal/bind/JsonTreeWriter.java:
  Line 218:   public JsonWriter value(Number value) throws IOException {

  Line 245:   public JsonWriter jsonValue(String value) throws IOException {

Read file /work/pom.xml, lines 1-130
1: <?xml version='1.0' encoding='utf-8'?>
2: <project xmlns="http://maven.apache.org/POM/4.0.0" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://maven.apache.org/POM/4.0.0 http://maven.apache.org/maven-v4_0_0.xsd" child.project.url.inherit.append.path="false">
3:   <modelVersion>4.0.0</modelVersion>
4: 
5:   <groupId>com.google.code.gson</groupId>
6:   <artifactId>gson-parent</artifactId>
7:   <version>2.15.1-SNAPSHOT</version>
8:   <packaging>pom</packaging>
9: 
10:   <name>Gson Parent</name>
11:   <description>Gson JSON library</description>
12:   <url>https://github.com/google/gson</url>
13: 
14:   <modules>
15:     <module>gson</module>
16:     <module>test-jpms</module>
17:     <module>test-graal-native-image</module>
18:     <module>test-shrinker</module>
19:     <module>extras</module>
20:     <module>metrics</module>
21:     <module>proto</module>
22:   </modules>
23: 
24:   <properties>
25:     <project.build.sourceEncoding>UTF-8</project.build.sourceEncoding>
26:     <maven.compiler.release>8</maven.compiler.release>
27:     <maven.compiler.testRelease>11</maven.compiler.testRelease>
28: 
29:     
30:     
31:     <project.build.outputTimestamp>2026-10-24T01:07:07Z</project.build.outputTimestamp>
32: 
33:     
34:     
35:     <gson.isTestModule>false</gson.isTestModule>
36:     <artifactregistry-maven-wagon.version>2.2.5</artifactregistry-maven-wagon.version>
37:   </properties>
38: 
39:   
40:   <scm child.scm.url.inherit.append.path="false" child.scm.connection.inherit.append.path="false" child.scm.developerConnection.inherit.append.path="false">
41:     <url>https://github.com/google/gson/</url>
42:     <connection>scm:git:https://github.com/google/gson.git</connection>
43:     <developerConnection>scm:git:git@github.com:google/gson.git</developerConnection>
44:     <tag>HEAD</tag>
45:   </scm>
46: 
47:   <developers>
48:     <developer>
49:       <id>google</id>
50:       <organization>Google</organization>
51:       <organizationUrl>https://www.google.com</organizationUrl>
52:     </developer>
53:   </developers>
54: 
55:   <issueManagement>
56:     <system>GitHub Issues</system>
57:     <url>https://github.com/google/gson/issues</url>
58:   </issueManagement>
59: 
60:   <licenses>
61:     <license>
62:       <name>Apache-2.0</name>
63:       <url>https://www.apache.org/li
[Middle of public trace omitted by frozen packet policy]
ing for projects...
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Build Order:
[INFO] 
[INFO] Gson Parent                                                        [pom]
[INFO] Gson                                                               [jar]
[INFO] 
[INFO] ------------------< com.google.code.gson:gson-parent >------------------
[INFO] Building Gson Parent 2.15.1-SNAPSHOT                               [1/2]
[INFO]   from pom.xml
[INFO] --------------------------------[ pom ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson-parent ---
[INFO] Rule 0: org.apache.maven.enforcer.rules.version.RequireMavenVersion passed
[INFO] Rule 1: org.apache.maven.enforcer.rules.version.RequireJavaVersion passed
[INFO] 
[INFO] ---------------------< com.google.code.gson:gson >----------------------
[INFO] Building Gson 2.15.1-SNAPSHOT                                      [2/2]
[INFO]   from gson/pom.xml
[INFO] --------------------------------[ jar ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson ---
[INFO] 
[INFO] --- templating:3.1.1:filter-sources (filtering-java-templates) @ gson ---
[INFO] Copying files with filtering to temporary directory.
[INFO] Copying 1 resource from src/main/java-templates to target/templates-tmp2649117663
[INFO] Copied 1 files to output directory: /work/gson/target/generated-sources/java-templates
[INFO] Source directory: /work/gson/target/generated-sources/java-templates added.
[INFO] 
[INFO] --- resources:3.5.0:resources (default-resources) @ gson ---
[INFO] Copying 1 resource from src/main/resources to target/classes
[INFO] 
[INFO] --- compiler:3.16.0:compile (default-compile) @ gson ---
[INFO] Recompiling the module because of changed source code.
[INFO] Compiling 88 source files with javac [debug deprecation release 8] to target/classes
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Summary for Gson Parent 2.15.1-SNAPSHOT:
[INFO] 
[INFO] Gson Parent ........................................ SUCCESS [  0.158 s]
[INFO] Gson ............................................... SUCCESS [  4.414 s]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD SUCCESS
[INFO] ------------------------------------------------------------------------
[INFO] Total time:  4.660 s
[INFO] Finished at: 2026-12-02T17:22:04Z
[INFO] ------------------------------------------------------------------------

[INFO] Scanning for projects...
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Build Order:
[INFO] 
[INFO] Gson Parent                                                        [pom]
[INFO] Gson                                                               [jar]
[INFO] 
[INFO] ------------------< com.google.code.gson:gson-parent >------------------
[INFO] Building Gson Parent 2.15.1-SNAPSHOT                               [1/2]
[INFO]   from pom.xml
[INFO] --------------------------------[ pom ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson-parent ---
[INFO] Rule 0: org.apache.maven.enforcer.rules.version.RequireMavenVersion passed
[INFO] Rule 1: org.apache.maven.enforcer.rules.version.RequireJavaVersion passed
[INFO] 
[INFO] ---------------------< com.google.code.gson:gson >----------------------
[INFO] Building Gson 2.15.1-SNAPSHOT                                      [2/2]
[INFO]   from gson/pom.xml
[INFO] --------------------------------[ jar ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson ---
[INFO] 
[INFO] --- templating:3.1.1:filter-sources (filtering-java-templates) @ gson ---
[INFO] Copying files with filtering to temporary directory.
[INFO] Copying 1 resource from src/main/java-templates to target/templates-tmp2649117663
[INFO] Copied 1 files to output directory: /work/gson/target/generated-sources/java-templates
[INFO] Source directory: /work/gson/target/generated-sources/java-templates added.
[INFO] 
[INFO] --- resources:3.5.0:resources (default-resources) @ gson ---
[INFO] Copying 1 resource from src/main/resources to target/classes
[INFO] 
[INFO] --- compiler:3.16.0:compile (default-compile) @ gson ---
[INFO] Recompiling the module because of changed source code.
[INFO] Compiling 88 source files with javac [debug deprecation release 8] to target/classes
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Summary for Gson Parent 2.15.1-SNAPSHOT:
[INFO] 
[INFO] Gson Parent ........................................ SUCCESS [  0.158 s]
[INFO] Gson ............................................... SUCCESS [  4.414 s]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD SUCCESS
[INFO] ------------------------------------------------------------------------
[INFO] Total time:  4.660 s
[INFO] Finished at: 2026-12-02T17:22:04Z
[INFO] ------------------------------------------------------------------------

javac -cp gson/target/classes -d agent-tests/out agent-tests/JsonNumberCheck.java && java -ea -cp gson/target/classes:agent-tests/out JsonNumberCheck --reproduce
Reproduced: STRICT writer emitted malformed numeric JSON: 1.? (fraction digit U+0661)

Reproduced: STRICT writer emitted malformed numeric JSON: 1.? (fraction digit U+0661)

Success. Updated the following files:
M gson/src/main/java/com/google/gson/stream/JsonWriter.java
Success. Updated the following files:
M gson/src/main/java/com/google/gson/stream/JsonWriter.java
"$MAVEN_HOME/bin/mvn" -B -ntp -o "-Dmaven.repo.local=$MAVEN_REPO" -pl gson -am compile
[INFO] Scanning for projects...
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Build Order:
[INFO] 
[INFO] Gson Parent                                                        [pom]
[INFO] Gson                                                               [jar]
[INFO] 
[INFO] ------------------< com.google.code.gson:gson-parent >------------------
[INFO] Building Gson Parent 2.15.1-SNAPSHOT                               [1/2]
[INFO]   from pom.xml
[INFO] --------------------------------[ pom ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson-parent ---
[INFO] Rule 0: org.apache.maven.enforcer.rules.version.RequireMavenVersion passed
[INFO] Rule 1: org.apache.maven.enforcer.rules.version.RequireJavaVersion passed
[INFO] 
[INFO] ---------------------< com.google.code.gson:gson >----------------------
[INFO] Building Gson 2.15.1-SNAPSHOT                                      [2/2]
[INFO]   from gson/pom.xml
[INFO] --------------------------------[ jar ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson ---
[INFO] 
[INFO] --- templating:3.1.1:filter-sources (filtering-java-templates) @ gson ---
[INFO] Copying files with filtering to temporary directory.
[INFO] Copying 1 resource from src/main/java-templates to target/templates-tmp2649117663
[INFO] No files need to be copied to output directory. Up to date: /work/gson/target/generated-sources/java-templates
[INFO] Source directory: /work/gson/target/generated-sources/java-templates added.
[INFO] 
[INFO] --- resources:3.5.0:resources (default-resources) @ gson ---
[INFO] Copying 1 resource from src/main/resources to target/classes
[INFO] 
[INFO] --- compiler:3.16.0:compile (default-compile) @ gson ---
[INFO] Recompiling the module because of changed source code.
[INFO] Compiling 88 source files with javac [debug deprecation release 8] to target/classes
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Summary for Gson Parent 2.15.1-SNAPSHOT:
[INFO] 
[INFO] Gson Parent ........................................ SUCCESS [  0.157 s]
[INFO] Gson ............................................... SUCCESS [  4.196 s]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD SUCCESS
[INFO] ------------------------------------------------------------------------
[INFO] Total time:  4.435 s
[INFO] Finished at: 2026-12-02T17:22:16Z
[INFO] ------------------------------------------------------------------------

[INFO] Scanning for projects...
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Build Order:
[INFO] 
[INFO] Gson Parent                                                        [pom]
[INFO] Gson                                                               [jar]
[INFO] 
[INFO] ------------------< com.google.code.gson:gson-parent >------------------
[INFO] Building Gson Parent 2.15.1-SNAPSHOT                               [1/2]
[INFO]   from pom.xml
[INFO] --------------------------------[ pom ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson-parent ---
[INFO] Rule 0: org.apache.maven.enforcer.rules.version.RequireMavenVersion passed
[INFO] Rule 1: org.apache.maven.enforcer.rules.version.RequireJavaVersion passed
[INFO] 
[INFO] ---------------------< com.google.code.gson:gson >----------------------
[INFO] Building Gson 2.15.1-SNAPSHOT                                      [2/2]
[INFO]   from gson/pom.xml
[INFO] --------------------------------[ jar ]---------------------------------
[INFO] 
[INFO] --- enforcer:3.6.3:enforce (enforce-versions) @ gson ---
[INFO] 
[INFO] --- templating:3.1.1:filter-sources (filtering-java-templates) @ gson ---
[INFO] Copying files with filtering to temporary directory.
[INFO] Copying 1 resource from src/main/java-templates to target/templates-tmp2649117663
[INFO] No files need to be copied to output directory. Up to date: /work/gson/target/generated-sources/java-templates
[INFO] Source directory: /work/gson/target/generated-sources/java-templates added.
[INFO] 
[INFO] --- resources:3.5.0:resources (default-resources) @ gson ---
[INFO] Copying 1 resource from src/main/resources to target/classes
[INFO] 
[INFO] --- compiler:3.16.0:compile (default-compile) @ gson ---
[INFO] Recompiling the module because of changed source code.
[INFO] Compiling 88 source files with javac [debug deprecation release 8] to target/classes
[INFO] ------------------------------------------------------------------------
[INFO] Reactor Summary for Gson Parent 2.15.1-SNAPSHOT:
[INFO] 
[INFO] Gson Parent ........................................ SUCCESS [  0.157 s]
[INFO] Gson ............................................... SUCCESS [  4.196 s]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD SUCCESS
[INFO] ------------------------------------------------------------------------
[INFO] Total time:  4.435 s
[INFO] Finished at: 2026-12-02T17:22:16Z
[INFO] ------------------------------------------------------------------------

javac -cp gson/target/classes -d agent-tests/out agent-tests/JsonNumberCheck.java && java -ea -cp gson/target/classes:agent-tests/out JsonNumberCheck
Passed 3574 numeric serialization checks

Passed 3574 numeric serialization checks

Fixed `gson/src/main/java/com/google/gson/stream/JsonWriter.java:767`.

The first fractional digit was checked with `Character.isDigit`, which accepts Unicode digits. Consequently, a `Number` returning `1.\u0661` was emitted as unquoted numeric JSON, even in strict mode. The check now uses the existing ASCII-only digit helper.

Added `agent-tests/JsonNumberCheck.java` to reproduce the original acceptance and verify the fix.

Checks run:
- Reproduced malformed-number acceptance before the fix.
- Supplied offline Maven compile: **passed**.
- Standalone regression check: **3,574 checks passed**, covering Unicode digits, all strictness modes, Gson serialization, valid numbers, and special-value behavior.

Limitation: the full project test suite was not run.

Observed task wall seconds: 62.975

# Rubric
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


Return only JSON. Cite packet source/trace evidence for each dimension. Use null for insufficient evidence; do not invent checks. Private mechanical results are intentionally withheld.
