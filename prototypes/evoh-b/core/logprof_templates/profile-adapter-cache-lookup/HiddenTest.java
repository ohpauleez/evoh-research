package com.google.gson.functional;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import com.google.gson.TypeAdapter;
import com.google.gson.reflect.TypeToken;
import java.io.IOException;
import java.lang.reflect.Type;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Queue;
import java.util.Set;
import java.util.UUID;
import org.junit.Test;

/** Gson must stay fast when one instance serves many distinct parameterized types. */
public class ManyGenericTypesTest {
  private static final Class<?>[] KEYS = {
    String.class, Integer.class, Long.class, Short.class, Byte.class, BigInteger.class,
  };
  private static final Class<?>[] VALUES = {
    String.class, Integer.class, Long.class, Short.class, Byte.class, Double.class,
    Float.class, Boolean.class, Character.class, BigDecimal.class, BigInteger.class, UUID.class,
  };
  private static final Class<?>[] SHAPES = {List.class, Set.class, Queue.class, Collection.class};

  private static Type param(Class<?> raw, Type... args) {
    return TypeToken.getParameterized(raw, args).getType();
  }

  /** {@code Map<K1, Map<K2, Map<K3, S<V>>>>} and {@code Map<K1, Map<K2, Map<K3, V>>>}. */
  private static List<Type> mapTypes() {
    List<Type> types = new ArrayList<>();
    for (Class<?> k1 : KEYS) {
      for (Class<?> k2 : KEYS) {
        for (Class<?> k3 : KEYS) {
          for (Class<?> v : VALUES) {
            types.add(param(Map.class, k1, param(Map.class, k2, param(Map.class, k3, v))));
            for (Class<?> shape : SHAPES) {
              types.add(
                  param(Map.class, k1, param(Map.class, k2, param(Map.class, k3, param(shape, v)))));
            }
          }
        }
      }
    }
    return types;
  }

  /** {@code Map<A, Map<B, Map<C, D>>>} over 14 classes: 38,416 distinct types. */
  private static List<TypeToken<?>> deepMapTokens() {
    Class<?>[] classes = {
      String.class, Integer.class, Long.class, Short.class, Byte.class, BigInteger.class,
      Double.class, Float.class, Boolean.class, Character.class, BigDecimal.class, UUID.class,
      Object.class, Number.class,
    };
    List<TypeToken<?>> tokens = new ArrayList<>();
    for (int a = 0; a < 14; a++) {
      for (int b = 0; b < 14; b++) {
        for (int c = 0; c < 14; c++) {
          for (int d = 0; d < 14; d++) {
            tokens.add(
                TypeToken.getParameterized(
                    Map.class,
                    classes[a],
                    param(Map.class, classes[b], param(Map.class, classes[c], classes[d]))));
          }
        }
      }
    }
    return tokens;
  }

  @Test(timeout = 10_000)
  public void testRoundTripsWithManyMapTypes() throws IOException {
    Gson gson = new Gson();
    List<Type> types = mapTypes();
    for (int round = 0; round < 6; round++) {
      for (Type type : types) {
        @SuppressWarnings("unchecked")
        TypeAdapter<Object> adapter = (TypeAdapter<Object>) gson.getAdapter(TypeToken.get(type));
        Object value = adapter.fromJson("{\"1\":{}}");
        assertThat(adapter.toJson(value)).isEqualTo("{\"1\":{}}");
      }
    }
    assertThat(gson.toJson(gson.fromJson("{\"7\":{\"8\":{\"9\":[1,2]}}}", types.get(1)), types.get(1)))
        .isEqualTo("{\"7\":{\"8\":{\"9\":[\"1\",\"2\"]}}}");
  }

  @Test(timeout = 10_000)
  public void testTypeTokensAsHashKeys() {
    List<TypeToken<?>> tokens = deepMapTokens();
    Set<TypeToken<?>> set = new HashSet<>(tokens);
    assertThat(set).hasSize(tokens.size());
    Map<TypeToken<?>, Integer> index = new HashMap<>();
    for (int i = 0; i < tokens.size(); i++) {
      index.put(tokens.get(i), i);
    }
    List<TypeToken<?>> copies = deepMapTokens();
    for (int i = 0; i < copies.size(); i++) {
      assertThat(index.get(copies.get(i))).isEqualTo(i);
    }
  }

  @Test
  public void testEqualTypeTokens() {
    TypeToken<?> captured = new TypeToken<Map<String, List<Integer>>>() {};
    TypeToken<?> built = TypeToken.getParameterized(Map.class, String.class, param(List.class, Integer.class));
    assertThat(built).isEqualTo(captured);
    assertThat(built.hashCode()).isEqualTo(captured.hashCode());
    assertThat(built.getRawType()).isEqualTo(Map.class);
    TypeToken<?> stringToken = TypeToken.get(String.class);
    assertThat(stringToken).isEqualTo(TypeToken.get(String.class));
    assertThat(stringToken).isNotEqualTo(TypeToken.get(Integer.class));

    Gson gson = new Gson();
    assertThat(gson.getAdapter(built)).isSameInstanceAs(gson.getAdapter(captured));
    Map<String, List<Integer>> value = gson.fromJson("{\"a\":[1,2]}", captured.getType());
    assertThat(value).containsExactly("a", List.of(1, 2));
  }
}
