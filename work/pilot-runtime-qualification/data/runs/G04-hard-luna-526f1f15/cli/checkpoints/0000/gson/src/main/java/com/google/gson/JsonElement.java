/*
 * Copyright (C) 2008 Google Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package com.google.gson;

import com.google.errorprone.annotations.CanIgnoreReturnValue;
import com.google.gson.internal.Streams;
import com.google.gson.stream.JsonWriter;
import java.io.IOException;
import java.math.BigDecimal;
import java.math.BigInteger;

/** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */





































































public abstract class JsonElement {
  private static final int DEFAULT_JSON_BUFFER_SIZE = 256;

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */




  @Deprecated
  public JsonElement() {}

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */





  public abstract JsonElement deepCopy();

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */




  public boolean isJsonArray() {
    return this instanceof JsonArray;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */




  public boolean isJsonObject() {
    return this instanceof JsonObject;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */




  public boolean isJsonPrimitive() {
    return this instanceof JsonPrimitive;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */





  public boolean isJsonNull() {
    return this instanceof JsonNull;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */








  public JsonObject getAsJsonObject() {
    if (isJsonObject()) {
      return (JsonObject) this;
    }
    throw new IllegalStateException("Not a JSON Object: " + this);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */







  public JsonArray getAsJsonArray() {
    if (isJsonArray()) {
      return (JsonArray) this;
    }
    throw new IllegalStateException("Not a JSON Array: " + this);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */








  public JsonPrimitive getAsJsonPrimitive() {
    if (isJsonPrimitive()) {
      return (JsonPrimitive) this;
    }
    throw new IllegalStateException("Not a JSON Primitive: " + this);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */








  @CanIgnoreReturnValue /* Intentional. */
  public JsonNull getAsJsonNull() {
    if (isJsonNull()) {
      return (JsonNull) this;
    }
    throw new IllegalStateException("Not a JSON Null: " + this);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */








  public boolean getAsBoolean() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */








  public Number getAsNumber() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */








  public String getAsString() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */









  public double getAsDouble() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */









  public float getAsFloat() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */









  public long getAsLong() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */









  public int getAsInt() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */










  public byte getAsByte() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */











  @Deprecated
  public char getAsCharacter() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */










  public BigDecimal getAsBigDecimal() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */










  public BigInteger getAsBigInteger() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */









  public short getAsShort() {
    throw new UnsupportedOperationException(getClass().getSimpleName());
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link Streams} {@link JsonWriter} {@link IOException} {@link BigDecimal} {@link BigInteger} */


































  @Override
  public String toString() {
    try {
      StringBuilder stringBuilder = newJsonStringBuilder();
      JsonWriter jsonWriter = new JsonWriter(Streams.writerForAppendable(stringBuilder));
      /* Intentional. */
      /* Intentional. */
      jsonWriter.setStrictness(Strictness.LENIENT);
      Streams.write(this, jsonWriter);
      return stringBuilder.toString();
    } catch (IOException e) {
      throw new AssertionError(e);
    }
  }

  static StringBuilder newJsonStringBuilder() {
    return new StringBuilder(DEFAULT_JSON_BUFFER_SIZE);
  }
}
