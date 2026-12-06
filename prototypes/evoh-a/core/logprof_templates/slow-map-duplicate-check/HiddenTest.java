package com.google.gson.functional;

import static com.google.common.truth.Truth.assertThat;
import static org.junit.Assert.assertThrows;

import com.google.gson.Gson;
import com.google.gson.JsonSyntaxException;
import com.google.gson.reflect.TypeToken;
import java.util.Map;
import org.junit.Test;

/** Deserializing large JSON objects into maps must take time linear in the number of entries. */
public class MapDeserializationScalingTest {
  private static final int SIZE = 200_000;
  private final Gson gson = new Gson();

  private static String object(int size) {
    StringBuilder json = new StringBuilder(size * 16 + 2).append('{');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append("\"key").append(i).append("\":").append(i);
    }
    return json.append('}').toString();
  }

  @Test(timeout = 10_000)
  public void testLargeStringKeyedMap() {
    Map<String, Integer> map = gson.fromJson(object(SIZE), new TypeToken<Map<String, Integer>>() {});
    assertThat(map).hasSize(SIZE);
    assertThat(map.get("key0")).isEqualTo(0);
    assertThat(map.get("key" + (SIZE - 1))).isEqualTo(SIZE - 1);
  }

  @Test(timeout = 10_000)
  public void testLargeIntegerKeyedMap() {
    Map<Integer, Integer> map = gson.fromJson(object(SIZE).replace("key", ""), new TypeToken<Map<Integer, Integer>>() {});
    assertThat(map).hasSize(SIZE);
    assertThat(map.get(SIZE - 1)).isEqualTo(SIZE - 1);
  }

  @Test
  public void testDuplicateKeysAreStillRejected() {
    TypeToken<Map<String, Integer>> type = new TypeToken<Map<String, Integer>>() {};
    String json = "{\"a\":1,\"b\":2,\"a\":3}";
    assertThrows(JsonSyntaxException.class, () -> gson.fromJson(json, type));
  }
}
