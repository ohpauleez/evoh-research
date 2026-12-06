package com.google.gson;

import static com.google.common.truth.Truth.assertThat;

import org.junit.Test;

/** Building large JSON arrays must take time linear in the number of elements. */
public class JsonArrayScalingTest {
  private static final int SIZE = 300_000;

  @Test(timeout = 10_000)
  public void testParseLargeArray() {
    StringBuilder json = new StringBuilder(SIZE * 4 + 2).append('[');
    for (int i = 0; i < SIZE; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append(i % 1000);
    }
    JsonArray array = JsonParser.parseString(json.append(']').toString()).getAsJsonArray();
    assertThat(array.size()).isEqualTo(SIZE);
    assertThat(array.get(SIZE - 1).getAsInt()).isEqualTo((SIZE - 1) % 1000);
  }

  @Test(timeout = 10_000)
  public void testAddManyElements() {
    JsonArray array = new JsonArray();
    for (int i = 0; i < SIZE; i++) {
      array.add(new JsonPrimitive(i));
    }
    assertThat(array.size()).isEqualTo(SIZE);
    assertThat(array.get(SIZE / 2).getAsInt()).isEqualTo(SIZE / 2);
  }

  @Test
  public void testAddNullAndCopy() {
    JsonArray array = new JsonArray();
    array.add((JsonElement) null);
    array.add(new JsonPrimitive("x"));
    assertThat(array.get(0)).isEqualTo(JsonNull.INSTANCE);
    assertThat(array.deepCopy()).isEqualTo(array);
  }
}
