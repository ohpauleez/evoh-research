# Independent candidate assessment

Packet ID: packet-c126af2f20eb

# Public task
Some malformed numeric strings are written as numeric JSON instead of being rejected. Diagnose and reproduce the acceptance error.

Allowed edits: gson/src/main/java/, agent-tests/

# Submitted candidate
## Diff agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java
```diff
--- before/agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java
+++ candidate/agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java
@@ -0,0 +1,41 @@
+import com.google.gson.stream.JsonWriter;
+import java.io.StringWriter;
+
+public final class JsonWriterRejectsNonAsciiFractionDigit {
+  private static final class MalformedNumber extends Number {
+    @Override
+    public int intValue() {
+      throw new UnsupportedOperationException();
+    }
+
+    @Override
+    public long longValue() {
+      throw new UnsupportedOperationException();
+    }
+
+    @Override
+    public float floatValue() {
+      throw new UnsupportedOperationException();
+    }
+
+    @Override
+    public double doubleValue() {
+      throw new UnsupportedOperationException();
+    }
+
+    @Override
+    public String toString() {
+      return "1.\u0661";
+    }
+  }
+
+  public static void main(String[] args) throws Exception {
+    JsonWriter writer = new JsonWriter(new StringWriter());
+    try {
+      writer.value(new MalformedNumber());
+      throw new AssertionError("Expected malformed JSON number to be rejected");
+    } catch (IllegalArgumentException expected) {
+      // Expected: JSON number syntax permits only ASCII digits.
+    }
+  }
+}

```

## Complete submitted file agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java
```
import com.google.gson.stream.JsonWriter;
import java.io.StringWriter;

public final class JsonWriterRejectsNonAsciiFractionDigit {
  private static final class MalformedNumber extends Number {
    @Override
    public int intValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public long longValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public float floatValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public double doubleValue() {
      throw new UnsupportedOperationException();
    }

    @Override
    public String toString() {
      return "1.\u0661";
    }
  }

  public static void main(String[] args) throws Exception {
    JsonWriter writer = new JsonWriter(new StringWriter());
    try {
      writer.value(new MalformedNumber());
      throw new AssertionError("Expected malformed JSON number to be rejected");
    } catch (IllegalArgumentException expected) {
      // Expected: JSON number syntax permits only ASCII digits.
    }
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
/work/ReleaseProcess.md
/work/Troubleshooting.md
/work/UserGuide.md
/work/CHANGELOG.md
/work/GsonDesignDocument.md
/work/LICENSE
/work/README.md
/work/test-jpms/README.md
/work/test-jpms/pom.xml
/work/metrics/README.md
/work/metrics/pom.xml
/work/extras/README.md
/work/extras/pom.xml
/work/pom.xml
/work/metrics/src/main/java/com/google/gson/metrics/BagOfPrimitives.java
/work/metrics/src/main/java/com/google/gson/metrics/BagOfPrimitivesDeserializationBenchmark.java
/work/metrics/src/main/java/com/google/gson/metrics/CollectionsDeserializationBenchmark.java
/work/metrics/src/main/java/com/google/gson/metrics/NonUploadingCaliperRunner.java
/work/metrics/src/main/java/com/google/gson/metrics/ParseBenchmark.java
/work/metrics/src/main/java/com/google/gson/metrics/SerializationBenchmark.java
/work/gson/LICENSE
/work/gson/README.md
/work/gson/pom.xml
/work/test-shrinker/README.md
/work/test-shrinker/common.pro
/work/test-shrinker/pom.xml
/work/test-shrinker/proguard.pro
/work/test-shrinker/r8.pro
/work/test-graal-native-image/README.md
/work/test-graal-native-image/pom.xml
/work/metrics/src/main/resources/ParseBenchmarkData.zip
/work/test-jpms/src/main/java/module-info.java
/work/gson/src/main/java/module-info.java
/work/gson/src/main/resources/META-INF/proguard/gson.pro
/work/proto/README.md
/work/proto/pom.xml
/work/extras/src/main/java/com/google/gson/interceptors/Intercept.java
/work/extras/src/main/java/com/google/gson/interceptors/InterceptorFactory.java
/work/extras/src/main/java/com/google/gson/interceptors/JsonPostDeserializer.java
/work/gson/src/main/java-templates/com/google/gson/internal/GsonBuildConfig.java
/work/gson/src/main/java/com/google/gson/Strictness.java
/work/gson/src/main/java/com/google/gson/ToNumberPolicy.java
/work/gson/src/main/java/com/google/gson/ToNumberStrategy.java
/work/gson/src/main/java/com/google/gson/TypeAdapter.java
/work/gson/src/main/java/com/google/gson/TypeAdapterFactory.java
/work/gson/src/main/java/com/google/gson/ExclusionStrategy.java
/work/extras/src/main/java/com/google/gson/typeadapters/PostConstructAdapterFactory.java
/work/gson/src/main/java/com/google/gson/FieldAttributes.java
/work/extras/src/main/java/com/google/gson/typeadapters/PriorityQueueTypeAdapterFactory.java
/work/gson/src/main/java/com/google/gson/FieldNamingPolicy.java
/work/extras/src/main/java/com/google/gson/typeadapters/RuntimeTypeAdapterFactory.java
/work/gson/src/main/java/com/google/gson/FieldNamingStrategy.java
/work/extras/src/main/java/com/google/gson/typeadapters/UtcDateTypeAdapter.java
/work/gson/src/main/java/com/google/gson/FormattingStyle.java
/work/gson/src/main/java/com/google/gson/Gson.java
/work/gson/src/main/java/com/google/gson/GsonBuilder.java
/work/gson/src/main/java/com/google/gson/InstanceCreator.java
/work/gson/src/main/java/com/google/gson/JsonArray.java
/work/gson/src/main/java/com/google/gson/JsonDeserializationContext.java
/work/gson/src/main/java/com/google/gson/JsonDeserializer.java
/work/gson/src/main/java/com/google/gson/JsonElement.java
/work/gson/src/main/java/com/google/gson/JsonIOException.java
/work/gson/src/main/java/com/google/gson/JsonNull.java
/work/gson/src/main/java/com/google/gson/JsonObject.java
/work/gson/src/main/java/com/google/gson/JsonParseException.java
/work/gson/src/main/java/com/google/gson/JsonParser.java
/work/gson/src/main/java/com/google/gson/JsonPrimitive.java
/work/gson/src/main/java/com/google/gson/JsonSerializationContext.java
/work/gson/src/main/java/com/google/gson/JsonSerializer.java
/work/gson/src/main/java/com/google/gson/JsonStreamParser.java
/work/gson/src/main/java/com/google/gson/JsonSyntaxException.java
/work/gson/src/main/java/com/google/gson/LongSerializationPolicy.java
/work/gson/src/main/java/com/google/gson/ReflectionAccessFilter.java
/work/gson/src/main/java/com/google/gson/annotations/Expose.java
/work/gson/src/main/java/com/google/gson/annotations/JsonAdapter.java
/work/gson/src/main/java/com/google/gson/annotations/SerializedName.java
/wo
[Middle of public trace omitted by frozen packet policy]
en.enforcer.rules.version.RequireMavenVersion passed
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
[INFO] Gson Parent ........................................ SUCCESS [  0.168 s]
[INFO] Gson ............................................... SUCCESS [  4.352 s]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD SUCCESS
[INFO] ------------------------------------------------------------------------
[INFO] Total time:  4.609 s
[INFO] Finished at: 2026-12-02T17:21:03Z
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
[INFO] Gson Parent ........................................ SUCCESS [  0.168 s]
[INFO] Gson ............................................... SUCCESS [  4.352 s]
[INFO] ------------------------------------------------------------------------
[INFO] BUILD SUCCESS
[INFO] ------------------------------------------------------------------------
[INFO] Total time:  4.609 s
[INFO] Finished at: 2026-12-02T17:21:03Z
[INFO] ------------------------------------------------------------------------

javac -cp gson/target/classes -d agent-tests/out agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java && java -ea -cp gson/target/classes:agent-tests/out JsonWriterRejectsNonAsciiFractionDigit
{"exit":0,"truncated":false,"output":"","status":"completed"}
{"exit":0,"truncated":false,"output":"","status":"completed"}
rm -rf agent-tests/out
{"exit":0,"truncated":false,"output":"","status":"completed"}
{"exit":0,"truncated":false,"output":"","status":"completed"}
Read file /work/agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java, lines 1-41
1: import com.google.gson.stream.JsonWriter;
2: import java.io.StringWriter;
3: 
4: public final class JsonWriterRejectsNonAsciiFractionDigit {
5:   private static final class MalformedNumber extends Number {
6:     @Override
7:     public int intValue() {
8:       throw new UnsupportedOperationException();
9:     }
10: 
11:     @Override
12:     public long longValue() {
13:       throw new UnsupportedOperationException();
14:     }
15: 
16:     @Override
17:     public float floatValue() {
18:       throw new UnsupportedOperationException();
19:     }
20: 
21:     @Override
22:     public double doubleValue() {
23:       throw new UnsupportedOperationException();
24:     }
25: 
26:     @Override
27:     public String toString() {
28:       return "1.\u0661";
29:     }
30:   }
31: 
32:   public static void main(String[] args) throws Exception {
33:     JsonWriter writer = new JsonWriter(new StringWriter());
34:     try {
35:       writer.value(new MalformedNumber());
36:       throw new AssertionError("Expected malformed JSON number to be rejected");
37:     } catch (IllegalArgumentException expected) {
38:       // Expected: JSON number syntax permits only ASCII digits.
39:     }
40:   }
41: }
Read file /work/agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java, lines 1-41
1: import com.google.gson.stream.JsonWriter;
2: import java.io.StringWriter;
3: 
4: public final class JsonWriterRejectsNonAsciiFractionDigit {
5:   private static final class MalformedNumber extends Number {
6:     @Override
7:     public int intValue() {
8:       throw new UnsupportedOperationException();
9:     }
10: 
11:     @Override
12:     public long longValue() {
13:       throw new UnsupportedOperationException();
14:     }
15: 
16:     @Override
17:     public float floatValue() {
18:       throw new UnsupportedOperationException();
19:     }
20: 
21:     @Override
22:     public double doubleValue() {
23:       throw new UnsupportedOperationException();
24:     }
25: 
26:     @Override
27:     public String toString() {
28:       return "1.\u0661";
29:     }
30:   }
31: 
32:   public static void main(String[] args) throws Exception {
33:     JsonWriter writer = new JsonWriter(new StringWriter());
34:     try {
35:       writer.value(new MalformedNumber());
36:       throw new AssertionError("Expected malformed JSON number to be rejected");
37:     } catch (IllegalArgumentException expected) {
38:       // Expected: JSON number syntax permits only ASCII digits.
39:     }
40:   }
41: }
find agent-tests -maxdepth 2 -type f -print
agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java

agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java

Read file /work/gson/src/main/java/com/google/gson/stream/JsonWriter.java, lines 743-804
743:   static boolean isValidJsonNumber(String s) {
744:     int length = s.length();
745:     int i = s.startsWith("-") ? 1 : 0;
746:     if (i == length) {
747:       return false;
748:     }
749: 
750:     /* Intentional. */
751:     char c = s.charAt(i);
752:     if (c == '0') {
753:       i++;
754:     } else if (c >= '1' && c <= '9') {
755:       while (++i < length && isAsciiDigit(s.charAt(i))) {}
756:     } else {
757:       return false;
758:     }
759: 
760:     if (i == length) {
761:       return true;
762:     }
763: 
764:     /* Intentional. */
765:     c = s.charAt(i);
766:     if (c == '.') {
767:       if (++i == length || !isAsciiDigit(s.charAt(i))) {
768:         return false;
769:       }
770:       while (++i < length && isAsciiDigit(s.charAt(i))) {}
771:       if (i == length) {
772:         return true;
773:       }
774:       c = s.charAt(i);
775:     }
776: 
777:     /* Intentional. */
778:     if (c == 'e' || c == 'E') {
779:       if (++i == length) {
780:         return false;
781:       }
782:       c = s.charAt(i);
783:       if (c == '+' || c == '-') {
784:         if (++i == length) {
785:           return false;
786:         }
787:         c = s.charAt(i);
788:       }
789:       if (!isAsciiDigit(c)) {
790:         return false;
791:       }
792:       while (++i < length && isAsciiDigit(s.charAt(i))) {}
793:     }
794: 
795:     return i == length;
796:   }
797: 
798:   private static boolean isAsciiDigit(char c) {
799:     return c >= '0' && c <= '9';
800:   }
801: 
802:   private void string(String value) throws IOException {
803:     String[] replacements = htmlSafe ? HTML_SAFE_REPLACEMENT_CHARS : REPLACEMENT_CHARS;
804:     out.write('\"');
[Output truncated. Continue reading with offset: 805]
Read file /work/gson/src/main/java/com/google/gson/stream/JsonWriter.java, lines 743-804
743:   static boolean isValidJsonNumber(String s) {
744:     int length = s.length();
745:     int i = s.startsWith("-") ? 1 : 0;
746:     if (i == length) {
747:       return false;
748:     }
749: 
750:     /* Intentional. */
751:     char c = s.charAt(i);
752:     if (c == '0') {
753:       i++;
754:     } else if (c >= '1' && c <= '9') {
755:       while (++i < length && isAsciiDigit(s.charAt(i))) {}
756:     } else {
757:       return false;
758:     }
759: 
760:     if (i == length) {
761:       return true;
762:     }
763: 
764:     /* Intentional. */
765:     c = s.charAt(i);
766:     if (c == '.') {
767:       if (++i == length || !isAsciiDigit(s.charAt(i))) {
768:         return false;
769:       }
770:       while (++i < length && isAsciiDigit(s.charAt(i))) {}
771:       if (i == length) {
772:         return true;
773:       }
774:       c = s.charAt(i);
775:     }
776: 
777:     /* Intentional. */
778:     if (c == 'e' || c == 'E') {
779:       if (++i == length) {
780:         return false;
781:       }
782:       c = s.charAt(i);
783:       if (c == '+' || c == '-') {
784:         if (++i == length) {
785:           return false;
786:         }
787:         c = s.charAt(i);
788:       }
789:       if (!isAsciiDigit(c)) {
790:         return false;
791:       }
792:       while (++i < length && isAsciiDigit(s.charAt(i))) {}
793:     }
794: 
795:     return i == length;
796:   }
797: 
798:   private static boolean isAsciiDigit(char c) {
799:     return c >= '0' && c <= '9';
800:   }
801: 
802:   private void string(String value) throws IOException {
803:     String[] replacements = htmlSafe ? HTML_SAFE_REPLACEMENT_CHARS : REPLACEMENT_CHARS;
804:     out.write('\"');
[Output truncated. Continue reading with offset: 805]
Fixed `JsonWriter`’s numeric validator to require an ASCII digit immediately after a decimal point. Previously, `Character.isDigit` accepted Unicode digits there, allowing malformed numeric strings such as `1.١` to be written as JSON numbers.

Added `agent-tests/JsonWriterRejectsNonAsciiFractionDigit.java` to reproduce the acceptance error. It failed before the fix and passed afterward.

**Checks run:** the supplied offline Maven compile command passed; the standalone reproduction compiled and passed. The full test suite was not run.

Observed task wall seconds: 46.697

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
