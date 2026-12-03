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
import com.google.gson.internal.NonNullElementWrapperList;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;

/** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */














public final class JsonArray extends JsonElement implements Iterable<JsonElement> {
  private final ArrayList<JsonElement> elements;

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */
  @SuppressWarnings("deprecation") /* Intentional. */
  public JsonArray() {
    elements = new ArrayList<>();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */






  @SuppressWarnings("deprecation") /* Intentional. */
  public JsonArray(int capacity) {
    elements = new ArrayList<>(capacity);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */




  @Override
  public JsonArray deepCopy() {
    if (!elements.isEmpty()) {
      JsonArray result = new JsonArray(elements.size());
      for (JsonElement element : elements) {
        result.add(element.deepCopy());
      }
      return result;
    }
    return new JsonArray();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */





  public void add(Boolean bool) {
    elements.add(bool == null ? JsonNull.INSTANCE : JsonPrimitive.of(bool));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */





  public void add(Character character) {
    elements.add(character == null ? JsonNull.INSTANCE : new JsonPrimitive(character));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */





  public void add(Number number) {
    elements.add(number == null ? JsonNull.INSTANCE : new JsonPrimitive(number));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */





  public void add(String string) {
    elements.add(string == null ? JsonNull.INSTANCE : new JsonPrimitive(string));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */




  public void add(JsonElement element) {
    if (element == null) {
      element = JsonNull.INSTANCE;
    }
    elements.add(element);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */




  public void addAll(JsonArray array) {
    elements.addAll(array.elements);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @CanIgnoreReturnValue
  public JsonElement set(int index, JsonElement element) {
    return elements.set(index, element == null ? JsonNull.INSTANCE : element);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @CanIgnoreReturnValue
  public boolean remove(JsonElement element) {
    return elements.remove(element);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */









  @CanIgnoreReturnValue
  public JsonElement remove(int index) {
    return elements.remove(index);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */






  public boolean contains(JsonElement element) {
    return elements.contains(element);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */




  public int size() {
    return elements.size();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */





  public boolean isEmpty() {
    return elements.isEmpty();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */





  @Override
  public Iterator<JsonElement> iterator() {
    return elements.iterator();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  public JsonElement get(int i) {
    return elements.get(i);
  }

  private JsonElement getAsSingleElement() {
    int size = elements.size();
    if (size == 1) {
      return elements.get(0);
    }
    throw new IllegalStateException("Array must have size 1, but has size " + size);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public Number getAsNumber() {
    return getAsSingleElement().getAsNumber();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public String getAsString() {
    return getAsSingleElement().getAsString();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public double getAsDouble() {
    return getAsSingleElement().getAsDouble();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */








  @Override
  public BigDecimal getAsBigDecimal() {
    return getAsSingleElement().getAsBigDecimal();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */








  @Override
  public BigInteger getAsBigInteger() {
    return getAsSingleElement().getAsBigInteger();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public float getAsFloat() {
    return getAsSingleElement().getAsFloat();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public long getAsLong() {
    return getAsSingleElement().getAsLong();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public int getAsInt() {
    return getAsSingleElement().getAsInt();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public byte getAsByte() {
    return getAsSingleElement().getAsByte();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */









  @Deprecated
  @Override
  public char getAsCharacter() {
    return getAsSingleElement().getAsCharacter();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public short getAsShort() {
    return getAsSingleElement().getAsShort();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */







  @Override
  public boolean getAsBoolean() {
    return getAsSingleElement().getAsBoolean();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */










  public List<JsonElement> asList() {
    return new NonNullElementWrapperList<>(elements);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */



  @Override
  public boolean equals(Object o) {
    return (o == this) || (o instanceof JsonArray && ((JsonArray) o).elements.equals(elements));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link NonNullElementWrapperList} {@link BigDecimal} {@link BigInteger} {@link ArrayList} {@link Iterator} {@link List} */



  @Override
  public int hashCode() {
    return elements.hashCode();
  }
}
