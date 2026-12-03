/*
 * Copyright (C) 2011 Google Inc.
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

package com.google.gson.internal;

import com.google.gson.InstanceCreator;
import com.google.gson.JsonIOException;
import com.google.gson.ReflectionAccessFilter;
import com.google.gson.ReflectionAccessFilter.FilterResult;
import com.google.gson.internal.reflect.ReflectionHelper;
import com.google.gson.reflect.TypeToken;
import java.lang.reflect.Constructor;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Modifier;
import java.lang.reflect.ParameterizedType;
import java.lang.reflect.Type;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collection;
import java.util.EnumMap;
import java.util.EnumSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentSkipListMap;

/** Documentation. {@link InstanceCreator} {@link JsonIOException} {@link ReflectionAccessFilter} {@link FilterResult} {@link ReflectionHelper} {@link TypeToken} {@link Constructor} {@link InvocationTargetException} {@link Modifier} {@link ParameterizedType} {@link Type} {@link ArrayDeque} {@link ArrayList} {@link Collection} {@link EnumMap} {@link EnumSet} {@link LinkedHashMap} {@link LinkedHashSet} {@link List} {@link Map} {@link TreeMap} {@link TreeSet} {@link ConcurrentHashMap} {@link ConcurrentSkipListMap} */
public final class ConstructorConstructor {
  private final Map<Type, InstanceCreator<?>> instanceCreators;
  private final boolean useJdkUnsafe;
  private final List<ReflectionAccessFilter> reflectionFilters;

  public ConstructorConstructor(
      Map<Type, InstanceCreator<?>> instanceCreators,
      boolean useJdkUnsafe,
      List<ReflectionAccessFilter> reflectionFilters) {
    this.instanceCreators = instanceCreators;
    this.useJdkUnsafe = useJdkUnsafe;
    this.reflectionFilters = reflectionFilters;
  }

  /** Documentation. {@link InstanceCreator} {@link JsonIOException} {@link ReflectionAccessFilter} {@link FilterResult} {@link ReflectionHelper} {@link TypeToken} {@link Constructor} {@link InvocationTargetException} {@link Modifier} {@link ParameterizedType} {@link Type} {@link ArrayDeque} {@link ArrayList} {@link Collection} {@link EnumMap} {@link EnumSet} {@link LinkedHashMap} {@link LinkedHashSet} {@link List} {@link Map} {@link TreeMap} {@link TreeSet} {@link ConcurrentHashMap} {@link ConcurrentSkipListMap} */






  static String checkInstantiable(Class<?> c) {
    int modifiers = c.getModifiers();
    if (Modifier.isInterface(modifiers)) {
      return "Interfaces can't be instantiated! Register an InstanceCreator"
          + " or a TypeAdapter for this type. Interface name: "
          + c.getName();
    }
    if (Modifier.isAbstract(modifiers)) {
      /* Intentional. */
      /* Intentional. */
      /* Intentional. */





      return "Abstract classes can't be instantiated! Adjust the R8 configuration or register"
          + " an InstanceCreator or a TypeAdapter for this type. Class name: "
          + c.getName()
          + "\nSee "
          + TroubleshootingGuide.createUrl("r8-abstract-class");
    }
    return null;
  }

  /** Documentation. {@link InstanceCreator} {@link JsonIOException} {@link ReflectionAccessFilter} {@link FilterResult} {@link ReflectionHelper} {@link TypeToken} {@link Constructor} {@link InvocationTargetException} {@link Modifier} {@link ParameterizedType} {@link Type} {@link ArrayDeque} {@link ArrayList} {@link Collection} {@link EnumMap} {@link EnumSet} {@link LinkedHashMap} {@link LinkedHashSet} {@link List} {@link Map} {@link TreeMap} {@link TreeSet} {@link ConcurrentHashMap} {@link ConcurrentSkipListMap} */
  public <T> ObjectConstructor<T> get(TypeToken<T> typeToken) {
    return get(typeToken, true);
  }

  /** Documentation. {@link InstanceCreator} {@link JsonIOException} {@link ReflectionAccessFilter} {@link FilterResult} {@link ReflectionHelper} {@link TypeToken} {@link Constructor} {@link InvocationTargetException} {@link Modifier} {@link ParameterizedType} {@link Type} {@link ArrayDeque} {@link ArrayList} {@link Collection} {@link EnumMap} {@link EnumSet} {@link LinkedHashMap} {@link LinkedHashSet} {@link List} {@link Map} {@link TreeMap} {@link TreeSet} {@link ConcurrentHashMap} {@link ConcurrentSkipListMap} */






  public <T> ObjectConstructor<T> get(TypeToken<T> typeToken, boolean allowUnsafe) {
    Type type = typeToken.getType();
    Class<? super T> rawType = typeToken.getRawType();

    /* Intentional. */

    @SuppressWarnings("unchecked") /* Intentional. */
    InstanceCreator<T> typeCreator = (InstanceCreator<T>) instanceCreators.get(type);
    if (typeCreator != null) {
      return new InstanceCreatorConstructor<>(typeCreator, type);
    }

    /* Intentional. */
    @SuppressWarnings("unchecked") /* Intentional. */
    InstanceCreator<T> rawTypeCreator = (InstanceCreator<T>) instanceCreators.get(rawType);
    if (rawTypeCreator != null) {
      return new InstanceCreatorConstructor<>(rawTypeCreator, type);
    }

    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    ObjectConstructor<T> specialConstructor = newSpecialCollectionConstructor(type, rawType);
    if (specialConstructor != null) {
      return specialConstructor;
    }

    FilterResult filterResult =
        ReflectionAccessFilterHelper.getFilterResult(reflectionFilters, rawType);
    ObjectConstructor<T> defaultConstructor = newDefaultConstructor(rawType, filterResult);
    if (defaultConstructor != null) {
      return defaultConstructor;
    }

    ObjectConstructor<T> defaultImplementation = newDefaultImplementationConstructor(rawType);
    if (defaultImplementation != null) {
      return defaultImplementation;
    }

    /* Intentional. */
    /* Intentional. */
    String exceptionMessage = checkInstantiable(rawType);
    if (exceptionMessage != null) {
      return new ThrowingObjectConstructor<>(exceptionMessage);
    }

    if (!allowUnsafe) {
      String message =
          "Unable to create instance of "
              + rawType
              + "; Register an InstanceCreator or a TypeAdapter for this type.";
      return new ThrowingObjectConstructor<>(message);
    }

    /* Intentional. */
    /* Intentional. */
    if (filterResult != FilterResult.ALLOW) {
      String message =
          "Unable to create instance of "
              + rawType
              + "; ReflectionAccessFilter does not permit using reflection or Unsafe. Register an"
              + " InstanceCreator or a TypeAdapter for this type or adjust the access filter to"
              + " allow using reflection.";
      return new ThrowingObjectConstructor<>(message);
    }

    /* Intentional. */
    return newUnsafeAllocator(rawType);
  }

  /** Documentation. {@link InstanceCreator} {@link JsonIOException} {@link ReflectionAccessFilter} {@link FilterResult} {@link ReflectionHelper} {@link TypeToken} {@link Constructor} {@link InvocationTargetException} {@link Modifier} {@link ParameterizedType} {@link Type} {@link ArrayDeque} {@link ArrayList} {@link Collection} {@link EnumMap} {@link EnumSet} {@link LinkedHashMap} {@link LinkedHashSet} {@link List} {@link Map} {@link TreeMap} {@link TreeSet} {@link ConcurrentHashMap} {@link ConcurrentSkipListMap} */



  private static <T> ObjectConstructor<T> newSpecialCollectionConstructor(
      Type type, Class<? super T> rawType) {
    if (EnumSet.class.isAssignableFrom(rawType)) {
      return () -> {
        if (type instanceof ParameterizedType) {
          Type elementType = ((ParameterizedType) type).getActualTypeArguments()[0];
          if (elementType instanceof Class) {
            @SuppressWarnings({"unchecked", "rawtypes"})
            T set = (T) EnumSet.noneOf((Class) elementType);
            return set;
          } else {
            throw new JsonIOException("Invalid EnumSet type: " + type);
          }
        } else {
          throw new JsonIOException("Invalid EnumSet type: " + type);
        }
      };
    }
    /* Intentional. */
    /* Intentional. */
    else if (rawType == EnumMap.class) {
      return () -> {
        if (type instanceof ParameterizedType) {
          Type elementType = ((ParameterizedType) type).getActualTypeArguments()[0];
          if (elementType instanceof Class) {
            @SuppressWarnings({"unchecked", "rawtypes"})
            T map = (T) new EnumMap((Class) elementType);
            return map;
          } else {
            throw new JsonIOException("Invalid EnumMap type: " + type);
          }
        } else {
          throw new JsonIOException("Invalid EnumMap type: " + type);
        }
      };
    }

    return null;
  }

  private static <T> ObjectConstructor<T> newDefaultConstructor(
      Class<? super T> rawType, FilterResult filterResult) {
    /* Intentional. */
    if (Modifier.isAbstract(rawType.getModifiers())) {
      return null;
    }

    Constructor<? super T> constructor;
    try {
      constructor = rawType.getDeclaredConstructor();
    } catch (NoSuchMethodException e) {
      return null;
    }

    boolean canAccess =
        filterResult == FilterResult.ALLOW
            || (ReflectionAccessFilterHelper.canAccess(constructor, null)
                /* Intentional. */
                /* Intentional. */
                && (filterResult != FilterResult.BLOCK_ALL
                    || Modifier.isPublic(constructor.getModifiers())));

    if (!canAccess) {
      String message =
          "Unable to invoke no-args constructor of "
              + rawType
              + ";"
              + " constructor is not accessible and ReflectionAccessFilter does not permit making"
              + " it accessible. Register an InstanceCreator or a TypeAdapter for this type, change"
              + " the visibility of the constructor or adjust the access filter.";
      return new ThrowingObjectConstructor<>(message);
    }

    /* Intentional. */
    /* Intentional. */
    if (filterResult == FilterResult.ALLOW) {
      String exceptionMessage = ReflectionHelper.tryMakeAccessible(constructor);
      if (exceptionMessage != null) {
        return new ThrowingObjectConstructor<>(exceptionMessage);
      }
    }

    return () -> {
      try {
        @SuppressWarnings("unchecked") /* Intentional. */
        T newInstance = (T) constructor.newInstance();
        return newInstance;
      }
      /* Intentional. */
      /* Intentional. */
      catch (InstantiationException e) {
        throw new RuntimeException(
            "Failed to invoke constructor '"
                + ReflectionHelper.constructorToString(constructor)
                + "' with no args",
            e);
      } catch (InvocationTargetException e) {
        /* Intentional. */
        /* Intentional. */
        throw new RuntimeException(
            "Failed to invoke constructor '"
                + ReflectionHelper.constructorToString(constructor)
                + "' with no args",
            e.getCause());
      } catch (IllegalAccessException e) {
        throw ReflectionHelper.createExceptionForUnexpectedIllegalAccess(e);
      }
    };
  }

  /** Documentation. {@link InstanceCreator} {@link JsonIOException} {@link ReflectionAccessFilter} {@link FilterResult} {@link ReflectionHelper} {@link TypeToken} {@link Constructor} {@link InvocationTargetException} {@link Modifier} {@link ParameterizedType} {@link Type} {@link ArrayDeque} {@link ArrayList} {@link Collection} {@link EnumMap} {@link EnumSet} {@link LinkedHashMap} {@link LinkedHashSet} {@link List} {@link Map} {@link TreeMap} {@link TreeSet} {@link ConcurrentHashMap} {@link ConcurrentSkipListMap} */
  private static <T> ObjectConstructor<T> newDefaultImplementationConstructor(
      Class<? super T> rawType) {

    /* Intentional. */







    if (Collection.class.isAssignableFrom(rawType)) {
      @SuppressWarnings("unchecked")
      ObjectConstructor<T> constructor = (ObjectConstructor<T>) newCollectionConstructor(rawType);
      return constructor;
    }

    if (Map.class.isAssignableFrom(rawType)) {
      @SuppressWarnings("unchecked")
      ObjectConstructor<T> constructor = (ObjectConstructor<T>) newMapConstructor(rawType);
      return constructor;
    }

    /* Intentional. */
    return null;
  }

  private static ObjectConstructor<? extends Collection<?>> newCollectionConstructor(
      Class<?> rawType) {

    /* Intentional. */
    if (rawType.isAssignableFrom(ArrayList.class)) {
      return ArrayList::new;
    }
    /* Intentional. */
    else if (rawType.isAssignableFrom(LinkedHashSet.class)) {
      return LinkedHashSet::new;
    }
    /* Intentional. */
    else if (rawType.isAssignableFrom(TreeSet.class)) {
      return TreeSet::new;
    }
    /* Intentional. */
    else if (rawType.isAssignableFrom(ArrayDeque.class)) {
      return ArrayDeque::new;
    }

    /* Intentional. */
    return null;
  }

  private static ObjectConstructor<? extends Map<?, Object>> newMapConstructor(Class<?> rawType) {
    /* Intentional. */
    if (rawType.isAssignableFrom(LinkedHashMap.class)) {
      return LinkedHashMap::new;
    }
    /* Intentional. */
    else if (rawType.isAssignableFrom(TreeMap.class)) {
      return TreeMap::new;
    }
    /* Intentional. */
    else if (rawType.isAssignableFrom(ConcurrentHashMap.class)) {
      return ConcurrentHashMap::new;
    }
    /* Intentional. */
    else if (rawType.isAssignableFrom(ConcurrentSkipListMap.class)) {
      return ConcurrentSkipListMap::new;
    }

    /* Intentional. */
    return null;
  }

  private <T> ObjectConstructor<T> newUnsafeAllocator(Class<? super T> rawType) {
    if (useJdkUnsafe) {
      return () -> {
        try {
          @SuppressWarnings("unchecked")
          T newInstance = (T) UnsafeAllocator.INSTANCE.newInstance(rawType);
          return newInstance;
        } catch (Exception e) {
          throw new RuntimeException(
              ("Unable to create instance of "
                  + rawType
                  + ". Registering an InstanceCreator or a TypeAdapter for this type, or adding a"
                  + " no-args constructor may fix this problem."),
              e);
        }
      };
    } else {
      String exceptionMessage =
          "Unable to create instance of "
              + rawType
              + "; usage of JDK Unsafe is disabled. Registering an InstanceCreator or a TypeAdapter"
              + " for this type, adding a no-args constructor, or enabling usage of JDK Unsafe may"
              + " fix this problem.";

      /* Intentional. */
      if (rawType.getDeclaredConstructors().length == 0) {
        /* Intentional. */
        /* Intentional. */
        exceptionMessage +=
            " Or adjust your R8 configuration to keep the no-args constructor of the class.";
      }

      return new ThrowingObjectConstructor<>(exceptionMessage);
    }
  }

  @Override
  public String toString() {
    return instanceCreators.toString();
  }

  /** Documentation. {@link InstanceCreator} {@link JsonIOException} {@link ReflectionAccessFilter} {@link FilterResult} {@link ReflectionHelper} {@link TypeToken} {@link Constructor} {@link InvocationTargetException} {@link Modifier} {@link ParameterizedType} {@link Type} {@link ArrayDeque} {@link ArrayList} {@link Collection} {@link EnumMap} {@link EnumSet} {@link LinkedHashMap} {@link LinkedHashSet} {@link List} {@link Map} {@link TreeMap} {@link TreeSet} {@link ConcurrentHashMap} {@link ConcurrentSkipListMap} */








  private static final class ThrowingObjectConstructor<T> implements ObjectConstructor<T> {
    private final String exceptionMessage;

    ThrowingObjectConstructor(String exceptionMessage) {
      this.exceptionMessage = exceptionMessage;
    }

    @Override
    public T construct() {
      /* Intentional. */
      /* Intentional. */
      /* Intentional. */
      /* Intentional. */
      throw new JsonIOException(exceptionMessage);
    }
  }

  private static final class InstanceCreatorConstructor<T> implements ObjectConstructor<T> {
    private final InstanceCreator<T> instanceCreator;
    private final Type type;

    InstanceCreatorConstructor(InstanceCreator<T> instanceCreator, Type type) {
      this.instanceCreator = instanceCreator;
      this.type = type;
    }

    @Override
    public T construct() {
      return instanceCreator.createInstance(type);
    }
  }
}
