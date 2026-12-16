package com.google.gson;

import static com.google.common.truth.Truth.assertThat;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.Test;

/** Building and reading large JSON objects must stay fast regardless of member name order. */
public class JsonObjectScalingTest {
  private static final int SIZE = 200_000;

  private static String key(int i) {
    String digits = Integer.toString(i);
    return "k" + "0000000".substring(digits.length()) + digits;
  }

  @Test(timeout = 10_000)
  public void testParseObjectWithSortedMemberNames() {
    StringBuilder json = new StringBuilder(SIZE * 16 + 2).append('{');
    for (int i = 0; i < SIZE; i++) {
      if (i > 0) {
        json.append(',');
      }
      json.append('"').append(key(i)).append("\":").append(i);
    }
    JsonObject object = JsonParser.parseString(json.append('}').toString()).getAsJsonObject();
    assertThat(object.size()).isEqualTo(SIZE);
    for (int i = 0; i < SIZE; i += 997) {
      assertThat(object.get(key(i)).getAsInt()).isEqualTo(i);
    }
  }

  @Test(timeout = 10_000)
  public void testAddManyMembersInDescendingOrder() {
    JsonObject object = new JsonObject();
    for (int i = SIZE - 1; i >= 0; i--) {
      object.addProperty(key(i), i);
    }
    assertThat(object.size()).isEqualTo(SIZE);
    assertThat(object.has(key(SIZE / 2))).isTrue();
    assertThat(object.keySet().iterator().next()).isEqualTo(key(SIZE - 1));
  }

  @Test
  public void testIterationOrderIsInsertionOrder() {
    JsonObject object = new JsonObject();
    object.addProperty("b", 1);
    object.addProperty("a", 2);
    object.addProperty("c", 3);
    object.remove("a");
    object.addProperty("a", 4);
    List<String> names = new ArrayList<>();
    for (Map.Entry<String, JsonElement> entry : object.entrySet()) {
      names.add(entry.getKey());
    }
    assertThat(names).containsExactly("b", "c", "a").inOrder();
  }
}
