/*
 * Copyright (C) 2014 Google Inc.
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

package com.google.gson.annotations;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.InstanceCreator;
import com.google.gson.JsonDeserializer;
import com.google.gson.JsonSerializer;
import com.google.gson.TypeAdapter;
import com.google.gson.TypeAdapterFactory;
import java.lang.annotation.ElementType;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import java.lang.annotation.Target;

/** Documentation. {@link Gson} {@link GsonBuilder} {@link InstanceCreator} {@link JsonDeserializer} {@link JsonSerializer} {@link TypeAdapter} {@link TypeAdapterFactory} {@link ElementType} {@link Retention} {@link RetentionPolicy} {@link Target} */



















































































/* Intentional. */
@Retention(RetentionPolicy.RUNTIME)
@Target({ElementType.TYPE, ElementType.FIELD})
public @interface JsonAdapter {

  /** Documentation. {@link Gson} {@link GsonBuilder} {@link InstanceCreator} {@link JsonDeserializer} {@link JsonSerializer} {@link TypeAdapter} {@link TypeAdapterFactory} {@link ElementType} {@link Retention} {@link RetentionPolicy} {@link Target} */



  Class<?> value();

  /** Documentation. {@link Gson} {@link GsonBuilder} {@link InstanceCreator} {@link JsonDeserializer} {@link JsonSerializer} {@link TypeAdapter} {@link TypeAdapterFactory} {@link ElementType} {@link Retention} {@link RetentionPolicy} {@link Target} */







  boolean nullSafe() default true;
}
