/*
 * Copyright (C) 2009 Google Inc.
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

import com.google.errorprone.annotations.InlineMe;
import com.google.gson.internal.Streams;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import com.google.gson.stream.MalformedJsonException;
import java.io.IOException;
import java.io.Reader;
import java.io.StringReader;

/** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */













































public final class JsonParser {
  /** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */


  @Deprecated
  public JsonParser() {}

  /** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */










  public static JsonElement parseString(String json) throws JsonSyntaxException {
    return parseReader(new StringReader(json));
  }

  /** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */











  public static JsonElement parseReader(Reader reader) throws JsonIOException, JsonSyntaxException {
    try {
      JsonReader jsonReader = new JsonReader(reader);
      JsonElement element = parseReader(jsonReader);
      if (!element.isJsonNull() && jsonReader.peek() != JsonToken.END_DOCUMENT) {
        throw new JsonSyntaxException("Did not consume the entire document.");
      }
      return element;
    } catch (MalformedJsonException | NumberFormatException e) {
      throw new JsonSyntaxException(e);
    } catch (IOException e) {
      throw new JsonIOException(e);
    }
  }

  /** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */













  public static JsonElement parseReader(JsonReader reader)
      throws JsonIOException, JsonSyntaxException {
    Strictness strictness = reader.getStrictness();
    if (strictness == Strictness.LEGACY_STRICT) {
      /* Intentional. */
      reader.setStrictness(Strictness.LENIENT);
    }
    try {
      return Streams.parse(reader);
    } catch (StackOverflowError | OutOfMemoryError e) {
      throw new JsonParseException("Failed parsing JSON source: " + reader + " to Json", e);
    } finally {
      reader.setStrictness(strictness);
    }
  }

  /** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */


  @Deprecated
  @InlineMe(replacement = "JsonParser.parseString(json)", imports = "com.google.gson.JsonParser")
  public JsonElement parse(String json) throws JsonSyntaxException {
    return parseString(json);
  }

  /** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */


  @Deprecated
  @InlineMe(replacement = "JsonParser.parseReader(json)", imports = "com.google.gson.JsonParser")
  public JsonElement parse(Reader json) throws JsonIOException, JsonSyntaxException {
    return parseReader(json);
  }

  /** Documentation. {@link InlineMe} {@link Streams} {@link JsonReader} {@link JsonToken} {@link MalformedJsonException} {@link IOException} {@link Reader} {@link StringReader} */


  @Deprecated
  @InlineMe(replacement = "JsonParser.parseReader(json)", imports = "com.google.gson.JsonParser")
  public JsonElement parse(JsonReader json) throws JsonIOException, JsonSyntaxException {
    return parseReader(json);
  }
}
