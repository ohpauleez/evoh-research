package com.google.gson.functional;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import org.junit.Test;

/** Deserializing large JSON arrays into Java arrays must take time linear in the array length. */
public class ArrayDeserializationScalingTest {
  private static final int SIZE = 400_000;
  private final Gson gson = new Gson();

  private static String numbers(int size) {
    StringBuilder json = new StringBuilder(size * 4 + 2).append('[');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append(i % 997);
    }
    return json.append(']').toString();
  }

  private static String strings(int size) {
    StringBuilder json = new StringBuilder(size * 6 + 2).append('[');
    for (int i = 0; i < size; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append("\"s").append(i % 89).append('"');
    }
    return json.append(']').toString();
  }

  @Test(timeout = 10_000)
  public void testLargeIntArray() {
    int[] values = gson.fromJson(numbers(SIZE), int[].class);
    assertThat(values).hasLength(SIZE);
    assertThat(values[0]).isEqualTo(0);
    assertThat(values[SIZE - 1]).isEqualTo((SIZE - 1) % 997);
  }

  @Test(timeout = 10_000)
  public void testLargeStringArray() {
    String[] values = gson.fromJson(strings(SIZE), String[].class);
    assertThat(values).hasLength(SIZE);
    assertThat(values[SIZE - 1]).isEqualTo("s" + ((SIZE - 1) % 89));
  }

  @Test
  public void testSmallArrays() {
    assertThat(gson.fromJson("[1,2,3]", int[].class)).asList().containsExactly(1, 2, 3).inOrder();
    assertThat(gson.fromJson("[]", String[].class)).isEmpty();
    assertThat(gson.fromJson("[[1],[2,3]]", int[][].class)[1]).asList().containsExactly(2, 3).inOrder();
  }
}
