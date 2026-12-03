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
import com.google.gson.internal.LinkedTreeMap;
import java.util.Map;
import java.util.Set;

/** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */















public final class JsonObject extends JsonElement {
  private final LinkedTreeMap<String, JsonElement> members = new LinkedTreeMap<>(false);

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */
  @SuppressWarnings("deprecation") /* Intentional. */
  public JsonObject() {}

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */




  @Override
  public JsonObject deepCopy() {
    JsonObject result = new JsonObject();
    for (Map.Entry<String, JsonElement> entry : members.entrySet()) {
      result.add(entry.getKey(), entry.getValue().deepCopy());
    }
    return result;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */







  public void add(String property, JsonElement value) {
    members.put(property, value == null ? JsonNull.INSTANCE : value);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */







  @CanIgnoreReturnValue
  public JsonElement remove(String property) {
    return members.remove(property);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */






  public void addProperty(String property, String value) {
    add(property, value == null ? JsonNull.INSTANCE : new JsonPrimitive(value));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */






  public void addProperty(String property, Number value) {
    add(property, value == null ? JsonNull.INSTANCE : new JsonPrimitive(value));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */






  public void addProperty(String property, Boolean value) {
    add(property, value == null ? JsonNull.INSTANCE : JsonPrimitive.of(value));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */






  public void addProperty(String property, Character value) {
    add(property, value == null ? JsonNull.INSTANCE : new JsonPrimitive(value));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */





  public Set<Map.Entry<String, JsonElement>> entrySet() {
    return members.entrySet();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */





  public Set<String> keySet() {
    return members.keySet();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */





  public int size() {
    return members.size();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */





  public boolean isEmpty() {
    return members.isEmpty();
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */





  public boolean has(String memberName) {
    return members.containsKey(memberName);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */





  public JsonElement get(String memberName) {
    return members.get(memberName);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */







  public JsonPrimitive getAsJsonPrimitive(String memberName) {
    return (JsonPrimitive) members.get(memberName);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */







  public JsonArray getAsJsonArray(String memberName) {
    return (JsonArray) members.get(memberName);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */







  public JsonObject getAsJsonObject(String memberName) {
    return (JsonObject) members.get(memberName);
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */










  public Map<String, JsonElement> asMap() {
    /* Intentional. */
    return members;
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */



  @Override
  public boolean equals(Object o) {
    return (o == this) || (o instanceof JsonObject && ((JsonObject) o).members.equals(members));
  }

  /** Documentation. {@link CanIgnoreReturnValue} {@link LinkedTreeMap} {@link Map} {@link Set} */



  @Override
  public int hashCode() {
    return members.hashCode();
  }
}
