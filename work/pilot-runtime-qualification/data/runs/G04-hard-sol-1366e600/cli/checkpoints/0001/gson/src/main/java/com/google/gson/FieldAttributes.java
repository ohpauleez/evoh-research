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

import java.lang.annotation.Annotation;
import java.lang.reflect.Field;
import java.lang.reflect.Type;
import java.util.Arrays;
import java.util.Collection;
import java.util.Objects;

/** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */








public final class FieldAttributes {
  private final Field field;

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */




  public FieldAttributes(Field f) {
    this.field = Objects.requireNonNull(f);
  }

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */




  public Class<?> getDeclaringClass() {
    return field.getDeclaringClass();
  }

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */




  public String getName() {
    return field.getName();
  }

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */


















  public Type getDeclaredType() {
    return field.getGenericType();
  }

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */
















  public Class<?> getDeclaredClass() {
    return field.getType();
  }

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */






  public <T extends Annotation> T getAnnotation(Class<T> annotation) {
    return field.getAnnotation(annotation);
  }

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */





  public Collection<Annotation> getAnnotations() {
    return Arrays.asList(field.getAnnotations());
  }

  /** Documentation. {@link Annotation} {@link Field} {@link Type} {@link Arrays} {@link Collection} {@link Objects} */










  public boolean hasModifier(int modifier) {
    return (field.getModifiers() & modifier) != 0;
  }

  @Override
  public String toString() {
    return field.toString();
  }
}
