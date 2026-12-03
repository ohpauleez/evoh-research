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

import static com.google.gson.GsonBuilder.newImmutableList;

import com.google.gson.annotations.JsonAdapter;
import com.google.gson.internal.ConstructorConstructor;
import com.google.gson.internal.Excluder;
import com.google.gson.internal.GsonBuildConfig;
import com.google.gson.internal.Primitives;
import com.google.gson.internal.Streams;
import com.google.gson.internal.bind.JsonAdapterAnnotationTypeAdapterFactory;
import com.google.gson.internal.bind.JsonTreeReader;
import com.google.gson.internal.bind.JsonTreeWriter;
import com.google.gson.internal.bind.SerializationDelegatingTypeAdapter;
import com.google.gson.reflect.TypeToken;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import com.google.gson.stream.JsonWriter;
import com.google.gson.stream.MalformedJsonException;
import java.io.EOFException;
import java.io.IOException;
import java.io.Reader;
import java.io.StringReader;
import java.io.Writer;
import java.lang.reflect.Type;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;

/** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */










































































































public final class Gson {

  private static final String JSON_NON_EXECUTABLE_PREFIX = ")]}'\n";

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */










  @SuppressWarnings("ThreadLocalUsage")
  private final ThreadLocal<Map<TypeToken<?>, TypeAdapter<?>>> threadLocalAdapterResults =
      new ThreadLocal<>();

  private final ConcurrentMap<TypeToken<?>, TypeAdapter<?>> typeTokenCache =
      new ConcurrentHashMap<>();

  private final ConstructorConstructor constructorConstructor;
  private final JsonAdapterAnnotationTypeAdapterFactory jsonAdapterFactory;

  final List<TypeAdapterFactory> factories;

  final Excluder excluder;
  final FieldNamingStrategy fieldNamingStrategy;
  final Map<Type, InstanceCreator<?>> instanceCreators;
  final boolean serializeNulls;
  final boolean complexMapKeySerialization;
  final boolean generateNonExecutableJson;
  final boolean htmlSafe;
  final FormattingStyle formattingStyle;
  final Strictness strictness;
  final boolean serializeSpecialFloatingPointValues;
  final boolean useJdkUnsafe;
  final String datePattern;
  final int dateStyle;
  final int timeStyle;
  final LongSerializationPolicy longSerializationPolicy;
  final List<TypeAdapterFactory> builderFactories;
  final List<TypeAdapterFactory> builderHierarchyFactories;
  final ToNumberStrategy objectToNumberStrategy;
  final ToNumberStrategy numberToNumberStrategy;
  final List<ReflectionAccessFilter> reflectionFilters;

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */






































  public Gson() {
    this(GsonBuilder.DEFAULT);
  }

  Gson(GsonBuilder builder) {
    this.excluder = builder.excluder;
    this.fieldNamingStrategy = builder.fieldNamingPolicy;
    this.instanceCreators = new HashMap<>(builder.instanceCreators);
    this.serializeNulls = builder.serializeNulls;
    this.complexMapKeySerialization = builder.complexMapKeySerialization;
    this.generateNonExecutableJson = builder.generateNonExecutableJson;
    this.htmlSafe = builder.escapeHtmlChars;
    this.formattingStyle = builder.formattingStyle;
    this.strictness = builder.strictness;
    this.serializeSpecialFloatingPointValues = builder.serializeSpecialFloatingPointValues;
    this.useJdkUnsafe = builder.useJdkUnsafe;
    this.longSerializationPolicy = builder.longSerializationPolicy;
    this.datePattern = builder.datePattern;
    this.dateStyle = builder.dateStyle;
    this.timeStyle = builder.timeStyle;
    this.builderFactories = newImmutableList(builder.factories);
    this.builderHierarchyFactories = newImmutableList(builder.hierarchyFactories);
    this.objectToNumberStrategy = builder.objectToNumberStrategy;
    this.numberToNumberStrategy = builder.numberToNumberStrategy;
    this.reflectionFilters = newImmutableList(builder.reflectionFilters);
    if (builder == GsonBuilder.DEFAULT) {
      this.constructorConstructor = GsonBuilder.DEFAULT_CONSTRUCTOR_CONSTRUCTOR;
      this.jsonAdapterFactory = GsonBuilder.DEFAULT_JSON_ADAPTER_ANNOTATION_TYPE_ADAPTER_FACTORY;
      this.factories = GsonBuilder.DEFAULT_TYPE_ADAPTER_FACTORIES;
    } else {
      this.constructorConstructor =
          new ConstructorConstructor(instanceCreators, useJdkUnsafe, reflectionFilters);
      this.jsonAdapterFactory = new JsonAdapterAnnotationTypeAdapterFactory(constructorConstructor);
      this.factories = builder.createFactories(constructorConstructor, jsonAdapterFactory);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */






  public GsonBuilder newBuilder() {
    return new GsonBuilder(this);
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */



  @Deprecated
  public Excluder excluder() {
    return excluder;
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */




  public FieldNamingStrategy fieldNamingStrategy() {
    return fieldNamingStrategy;
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */





  public boolean serializeNulls() {
    return serializeNulls;
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */





  public boolean htmlSafe() {
    return htmlSafe;
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */










  public <T> TypeAdapter<T> getAdapter(TypeToken<T> type) {
    Objects.requireNonNull(type, "type must not be null");
    TypeAdapter<?> cached = typeTokenCache.get(type);
    if (cached != null) {
      @SuppressWarnings("unchecked")
      TypeAdapter<T> adapter = (TypeAdapter<T>) cached;
      return adapter;
    }

    Map<TypeToken<?>, TypeAdapter<?>> threadCalls = threadLocalAdapterResults.get();
    boolean isInitialAdapterRequest = false;
    if (threadCalls == null) {
      threadCalls = new HashMap<>();
      threadLocalAdapterResults.set(threadCalls);
      isInitialAdapterRequest = true;
    } else {
      /* Intentional. */
      @SuppressWarnings("unchecked")
      TypeAdapter<T> ongoingCall = (TypeAdapter<T>) threadCalls.get(type);
      if (ongoingCall != null) {
        return ongoingCall;
      }
    }

    TypeAdapter<T> candidate = null;
    try {
      FutureTypeAdapter<T> call = new FutureTypeAdapter<>();
      threadCalls.put(type, call);

      for (TypeAdapterFactory factory : factories) {
        candidate = factory.create(this, type);
        if (candidate != null) {
          call.setDelegate(candidate);
          /* Intentional. */
          threadCalls.put(type, candidate);
          break;
        }
      }
    } finally {
      if (isInitialAdapterRequest) {
        threadLocalAdapterResults.remove();
      }
    }

    if (candidate == null) {
      throw new IllegalArgumentException(
          "Gson (" + GsonBuildConfig.VERSION + ") cannot handle " + type);
    }

    if (isInitialAdapterRequest) {
      /* Intentional. */





      typeTokenCache.putAll(threadCalls);
    }
    return candidate;
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */





  public <T> TypeAdapter<T> getAdapter(Class<T> type) {
    return getAdapter(TypeToken.get(type));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */




























































  public <T> TypeAdapter<T> getDelegateAdapter(TypeAdapterFactory skipPast, TypeToken<T> type) {
    Objects.requireNonNull(skipPast, "skipPast must not be null");
    Objects.requireNonNull(type, "type must not be null");

    if (jsonAdapterFactory.isClassJsonAdapterFactory(type, skipPast)) {
      skipPast = jsonAdapterFactory;
    }

    boolean skipPastFound = false;
    for (TypeAdapterFactory factory : factories) {
      if (!skipPastFound) {
        @SuppressWarnings("ReferenceEquality")
        boolean isSkipPast = factory == skipPast;
        if (isSkipPast) {
          skipPastFound = true;
        }
        continue;
      }

      TypeAdapter<T> candidate = factory.create(this, type);
      if (candidate != null) {
        return candidate;
      }
    }

    if (skipPastFound) {
      throw new IllegalArgumentException("Gson cannot serialize or deserialize " + type);
    } else {
      /* Intentional. */
      return getAdapter(type);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */













  public JsonElement toJsonTree(Object src) {
    if (src == null) {
      return JsonNull.INSTANCE;
    }
    return toJsonTree(src, src.getClass());
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */

















  public JsonElement toJsonTree(Object src, Type typeOfSrc) {
    JsonTreeWriter writer = new JsonTreeWriter();
    toJson(src, typeOfSrc, writer);
    return writer.get();
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */














  public String toJson(Object src) {
    if (src == null) {
      return toJson(JsonNull.INSTANCE);
    }
    return toJson(src, src.getClass());
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */

















  public String toJson(Object src, Type typeOfSrc) {
    StringBuilder writer = JsonElement.newJsonStringBuilder();
    toJson(src, typeOfSrc, writer);
    return writer.toString();
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */















  public void toJson(Object src, Appendable writer) throws JsonIOException {
    if (src != null) {
      toJson(src, src.getClass(), writer);
    } else {
      toJson(JsonNull.INSTANCE, writer);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */



















  public void toJson(Object src, Type typeOfSrc, Appendable writer) throws JsonIOException {
    try {
      JsonWriter jsonWriter = newJsonWriter(Streams.writerForAppendable(writer));
      toJson(src, typeOfSrc, jsonWriter);
    } catch (IOException e) {
      throw new JsonIOException(e);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */




















  public void toJson(Object src, Type typeOfSrc, JsonWriter writer) throws JsonIOException {
    @SuppressWarnings("unchecked")
    TypeAdapter<Object> adapter = (TypeAdapter<Object>) getAdapter(TypeToken.get(typeOfSrc));

    Strictness oldStrictness = writer.getStrictness();
    if (this.strictness != null) {
      writer.setStrictness(this.strictness);
    } else if (writer.getStrictness() == Strictness.LEGACY_STRICT) {
      /* Intentional. */
      writer.setStrictness(Strictness.LENIENT);
    }

    boolean oldHtmlSafe = writer.isHtmlSafe();
    boolean oldSerializeNulls = writer.getSerializeNulls();

    writer.setHtmlSafe(htmlSafe);
    writer.setSerializeNulls(serializeNulls);
    try {
      adapter.write(writer, src);
    } catch (IOException e) {
      throw new JsonIOException(e);
    } catch (AssertionError e) {
      throw new AssertionError(
          "AssertionError (Gson " + GsonBuildConfig.VERSION + "): " + e.getMessage(), e);
    } finally {
      writer.setStrictness(oldStrictness);
      writer.setHtmlSafe(oldHtmlSafe);
      writer.setSerializeNulls(oldSerializeNulls);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */






  public String toJson(JsonElement jsonElement) {
    StringBuilder writer = JsonElement.newJsonStringBuilder();
    toJson(jsonElement, writer);
    return writer.toString();
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */







  public void toJson(JsonElement jsonElement, Appendable writer) throws JsonIOException {
    try {
      JsonWriter jsonWriter = newJsonWriter(Streams.writerForAppendable(writer));
      toJson(jsonElement, jsonWriter);
    } catch (IOException e) {
      throw new JsonIOException(e);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */



















  public void toJson(JsonElement jsonElement, JsonWriter writer) throws JsonIOException {
    Strictness oldStrictness = writer.getStrictness();
    boolean oldHtmlSafe = writer.isHtmlSafe();
    boolean oldSerializeNulls = writer.getSerializeNulls();

    writer.setHtmlSafe(htmlSafe);
    writer.setSerializeNulls(serializeNulls);

    if (this.strictness != null) {
      writer.setStrictness(this.strictness);
    } else if (writer.getStrictness() == Strictness.LEGACY_STRICT) {
      /* Intentional. */
      writer.setStrictness(Strictness.LENIENT);
    }

    try {
      Streams.write(jsonElement, writer);
    } catch (IOException e) {
      throw new JsonIOException(e);
    } catch (AssertionError e) {
      throw new AssertionError(
          "AssertionError (Gson " + GsonBuildConfig.VERSION + "): " + e.getMessage(), e);
    } finally {
      writer.setStrictness(oldStrictness);
      writer.setHtmlSafe(oldHtmlSafe);
      writer.setSerializeNulls(oldSerializeNulls);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */
















  public JsonWriter newJsonWriter(Writer writer) throws IOException {
    if (generateNonExecutableJson) {
      writer.write(JSON_NON_EXECUTABLE_PREFIX);
    }
    JsonWriter jsonWriter = new JsonWriter(writer);
    jsonWriter.setFormattingStyle(formattingStyle);
    jsonWriter.setHtmlSafe(htmlSafe);
    jsonWriter.setStrictness(strictness == null ? Strictness.LEGACY_STRICT : strictness);
    jsonWriter.setSerializeNulls(serializeNulls);
    return jsonWriter;
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */











  public JsonReader newJsonReader(Reader reader) {
    JsonReader jsonReader = new JsonReader(reader);
    jsonReader.setStrictness(strictness == null ? Strictness.LEGACY_STRICT : strictness);
    return jsonReader;
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */






















  public <T> T fromJson(String json, Class<T> classOfT) throws JsonSyntaxException {
    return fromJson(json, TypeToken.get(classOfT));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */























  @SuppressWarnings({"unchecked", "TypeParameterUnusedInFormals"})
  public <T> T fromJson(String json, Type typeOfT) throws JsonSyntaxException {
    return (T) fromJson(json, TypeToken.get(typeOfT));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */

























  public <T> T fromJson(String json, TypeToken<T> typeOfT) throws JsonSyntaxException {
    if (json == null) {
      return null;
    }
    StringReader reader = new StringReader(json);
    return fromJson(reader, typeOfT);
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */






















  public <T> T fromJson(Reader json, Class<T> classOfT)
      throws JsonSyntaxException, JsonIOException {
    return fromJson(json, TypeToken.get(classOfT));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */
























  @SuppressWarnings({"unchecked", "TypeParameterUnusedInFormals"})
  public <T> T fromJson(Reader json, Type typeOfT) throws JsonIOException, JsonSyntaxException {
    return (T) fromJson(json, TypeToken.get(typeOfT));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */

























  public <T> T fromJson(Reader json, TypeToken<T> typeOfT)
      throws JsonIOException, JsonSyntaxException {
    JsonReader jsonReader = newJsonReader(json);
    T object = fromJson(jsonReader, typeOfT);
    assertFullConsumption(object, jsonReader);
    return object;
  }

  /* Intentional. */
  /* Intentional. */
  /* Intentional. */

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */































  @SuppressWarnings({"unchecked", "TypeParameterUnusedInFormals"})
  public <T> T fromJson(JsonReader reader, Type typeOfT)
      throws JsonIOException, JsonSyntaxException {
    return (T) fromJson(reader, TypeToken.get(typeOfT));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */



































  public <T> T fromJson(JsonReader reader, TypeToken<T> typeOfT)
      throws JsonIOException, JsonSyntaxException {
    boolean isEmpty = true;
    Strictness oldStrictness = reader.getStrictness();

    if (this.strictness != null) {
      reader.setStrictness(this.strictness);
    } else if (reader.getStrictness() == Strictness.LEGACY_STRICT) {
      /* Intentional. */
      reader.setStrictness(Strictness.LENIENT);
    }

    try {
      JsonToken unused = reader.peek();
      isEmpty = false;
      TypeAdapter<T> typeAdapter = getAdapter(typeOfT);
      T object = typeAdapter.read(reader);
      Class<?> expectedTypeWrapped = Primitives.wrap(typeOfT.getRawType());
      if (object != null && !expectedTypeWrapped.isInstance(object)) {
        throw new ClassCastException(
            "Type adapter '"
                + typeAdapter
                + "' returned wrong type; requested "
                + typeOfT.getRawType()
                + " but got instance of "
                + object.getClass()
                + "\nVerify that the adapter was registered for the correct type.");
      }
      return object;
    } catch (EOFException e) {
      /* Intentional. */



      if (isEmpty) {
        return null;
      }
      throw new JsonSyntaxException(e);
    } catch (IllegalStateException e) {
      throw new JsonSyntaxException(e);
    } catch (IOException e) {
      /* Intentional. */
      throw new JsonSyntaxException(e);
    } catch (AssertionError e) {
      throw new AssertionError(
          "AssertionError (Gson " + GsonBuildConfig.VERSION + "): " + e.getMessage(), e);
    } finally {
      reader.setStrictness(oldStrictness);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */




















  public <T> T fromJson(JsonElement json, Class<T> classOfT) throws JsonSyntaxException {
    return fromJson(json, TypeToken.get(classOfT));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */





















  @SuppressWarnings({"unchecked", "TypeParameterUnusedInFormals"})
  public <T> T fromJson(JsonElement json, Type typeOfT) throws JsonSyntaxException {
    return (T) fromJson(json, TypeToken.get(typeOfT));
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */





















  public <T> T fromJson(JsonElement json, TypeToken<T> typeOfT) throws JsonSyntaxException {
    if (json == null) {
      return null;
    }
    return fromJson(new JsonTreeReader(json), typeOfT);
  }

  private static void assertFullConsumption(Object obj, JsonReader reader) {
    try {
      if (obj != null && reader.peek() != JsonToken.END_DOCUMENT) {
        throw new JsonSyntaxException("JSON document was not fully consumed.");
      }
    } catch (MalformedJsonException e) {
      throw new JsonSyntaxException(e);
    } catch (IOException e) {
      throw new JsonIOException(e);
    }
  }

  /** Documentation. {@link JsonAdapter} {@link ConstructorConstructor} {@link Excluder} {@link GsonBuildConfig} {@link Primitives} {@link Streams} {@link JsonAdapterAnnotationTypeAdapterFactory} {@link JsonTreeReader} {@link JsonTreeWriter} {@link SerializationDelegatingTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonToken} {@link JsonWriter} {@link MalformedJsonException} {@link EOFException} {@link IOException} {@link Reader} {@link StringReader} {@link Writer} {@link Type} {@link HashMap} {@link List} {@link Map} {@link Objects} {@link ConcurrentHashMap} {@link ConcurrentMap} */







  static class FutureTypeAdapter<T> extends SerializationDelegatingTypeAdapter<T> {
    private TypeAdapter<T> delegate = null;

    public void setDelegate(TypeAdapter<T> typeAdapter) {
      if (delegate != null) {
        throw new AssertionError("Delegate is already set");
      }
      delegate = typeAdapter;
    }

    private TypeAdapter<T> delegate() {
      TypeAdapter<T> delegate = this.delegate;
      if (delegate == null) {
        /* Intentional. */
        /* Intentional. */
        /* Intentional. */
        throw new IllegalStateException(
            "Adapter for type with cyclic dependency has been used"
                + " before dependency has been resolved");
      }
      return delegate;
    }

    @Override
    public TypeAdapter<T> getSerializationDelegate() {
      return delegate();
    }

    @Override
    public T read(JsonReader in) throws IOException {
      return delegate().read(in);
    }

    @Override
    public void write(JsonWriter out, T value) throws IOException {
      delegate().write(out, value);
    }
  }

  @Override
  public String toString() {
    return "{serializeNulls:"
        + serializeNulls
        + ",factories:"
        + factories
        + ",instanceCreators:"
        + constructorConstructor
        + "}";
  }
}
