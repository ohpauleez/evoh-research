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

import com.google.gson.internal.LazilyParsedNumber;
import com.google.gson.internal.NumberLimits;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.util.Objects;

/** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */









public final class JsonPrimitive extends JsonElement {

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  public static final JsonPrimitive TRUE = new JsonPrimitive(true);

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  public static final JsonPrimitive FALSE = new JsonPrimitive(false);

  private final Object value;

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */





  /* Intentional. */
  /* Intentional. */
  /* Intentional. */
  @SuppressWarnings({"deprecation", "UnnecessaryBoxedVariable"})
  public JsonPrimitive(Boolean bool) {
    value = Objects.requireNonNull(bool);
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  @SuppressWarnings("deprecation") /* Intentional. */
  public JsonPrimitive(Number number) {
    value = Objects.requireNonNull(number);
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  @SuppressWarnings("deprecation") /* Intentional. */
  public JsonPrimitive(String string) {
    value = Objects.requireNonNull(string);
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */





  /* Intentional. */
  /* Intentional. */
  /* Intentional. */
  @SuppressWarnings({"deprecation", "UnnecessaryBoxedVariable"})
  public JsonPrimitive(Character c) {
    /* Intentional. */
    /* Intentional. */
    value = Objects.requireNonNull(c).toString();
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  public static JsonPrimitive of(boolean value) {
    return value ? TRUE : FALSE;
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  @Override
  public JsonPrimitive deepCopy() {
    return this;
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  public boolean isBoolean() {
    return value instanceof Boolean;
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */





  @Override
  public boolean getAsBoolean() {
    if (isBoolean()) {
      return (Boolean) value;
    }
    /* Intentional. */
    return Boolean.parseBoolean(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  public boolean isNumber() {
    return value instanceof Number;
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */






  @Override
  public Number getAsNumber() {
    if (value instanceof Number) {
      return (Number) value;
    } else if (value instanceof String) {
      return new LazilyParsedNumber((String) value);
    }
    throw new UnsupportedOperationException("Primitive is neither a number nor a string");
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  public boolean isString() {
    return value instanceof String;
  }

  /* Intentional. */
  @Override
  public String getAsString() {
    if (value instanceof String) {
      return (String) value;
    } else if (isNumber()) {
      return getAsNumber().toString();
    } else if (isBoolean()) {
      return ((Boolean) value).toString();
    }
    throw new AssertionError("Unexpected value type: " + value.getClass());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */


  @Override
  public double getAsDouble() {
    return isNumber() ? getAsNumber().doubleValue() : Double.parseDouble(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */


  @Override
  public BigDecimal getAsBigDecimal() {
    return value instanceof BigDecimal
        ? (BigDecimal) value
        : NumberLimits.parseBigDecimal(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */


  @Override
  public BigInteger getAsBigInteger() {
    return value instanceof BigInteger
        ? (BigInteger) value
        : isIntegral(this)
            ? BigInteger.valueOf(this.getAsNumber().longValue())
            : NumberLimits.parseBigInteger(this.getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */


  @Override
  public float getAsFloat() {
    return isNumber() ? getAsNumber().floatValue() : Float.parseFloat(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */





  @Override
  public long getAsLong() {
    return isNumber() ? getAsNumber().longValue() : Long.parseLong(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */


  @Override
  public short getAsShort() {
    return isNumber() ? getAsNumber().shortValue() : Short.parseShort(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */


  @Override
  public int getAsInt() {
    return isNumber() ? getAsNumber().intValue() : Integer.parseInt(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */


  @Override
  public byte getAsByte() {
    return isNumber() ? getAsNumber().byteValue() : Byte.parseByte(getAsString());
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */




  @Deprecated
  @Override
  public char getAsCharacter() {
    String s = getAsString();
    if (s.isEmpty()) {
      throw new UnsupportedOperationException("String value is empty");
    } else {
      return s.charAt(0);
    }
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */
  @Override
  public int hashCode() {
    if (value == null) {
      return 31;
    }
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    if (isIntegral(this)) {
      /* Intentional. */
      /* Intentional. */
      /* Intentional. */
      /* Intentional. */
      return hashOfDoubleValue(getAsNumber().doubleValue());
    }
    if (value instanceof Number) {
      /* Intentional. */
      /* Intentional. */
      /* Intentional. */
      return hashOfDoubleValue(getAsNumber().doubleValue());
    }
    return value.hashCode();
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */










  private static int hashOfDoubleValue(double doubleValue) {
    long longValue = (long) doubleValue;
    return (doubleValue == longValue) ? Long.hashCode(longValue) : Double.hashCode(doubleValue);
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */



  @Override
  public boolean equals(Object obj) {
    if (this == obj) {
      return true;
    }
    if (obj == null || getClass() != obj.getClass()) {
      return false;
    }
    JsonPrimitive other = (JsonPrimitive) obj;
    if (value == null) {
      return other.value == null;
    }
    if (isIntegral(this) && isIntegral(other)) {
      return (this.value instanceof BigInteger || other.value instanceof BigInteger)
          ? this.getAsBigInteger().equals(other.getAsBigInteger())
          : this.getAsNumber().longValue() == other.getAsNumber().longValue();
    }
    if (value instanceof Number && other.value instanceof Number) {
      if (isDecimal(this) && isDecimal(other)) {
        /* Intentional. */
        try {
          return this.getAsBigDecimal().compareTo(other.getAsBigDecimal()) == 0;
        } catch (NumberFormatException e) {
          /* Intentional. */
        }
      }

      double thisAsDouble = this.getAsDouble();
      double otherAsDouble = other.getAsDouble();
      /* Intentional. */
      return (thisAsDouble == otherAsDouble)
          || (Double.isNaN(thisAsDouble) && Double.isNaN(otherAsDouble));
    }
    return value.equals(other.value);
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */



  private static boolean isIntegral(JsonPrimitive primitive) {
    if (primitive.value instanceof Number) {
      Number number = (Number) primitive.value;
      return number instanceof BigInteger
          || number instanceof Long
          || number instanceof Integer
          || number instanceof Short
          || number instanceof Byte;
    }
    return false;
  }

  /** Documentation. {@link LazilyParsedNumber} {@link NumberLimits} {@link BigDecimal} {@link BigInteger} {@link Objects} */



  private static boolean isDecimal(JsonPrimitive primitive) {
    return primitive.value instanceof BigDecimal || primitive.value instanceof LazilyParsedNumber;
  }
}
