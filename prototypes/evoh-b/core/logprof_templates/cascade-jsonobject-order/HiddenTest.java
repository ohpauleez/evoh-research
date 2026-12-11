package com.google.gson;

import static com.google.common.truth.Truth.assertThat;

import java.util.ArrayList;
import java.util.List;
import org.junit.Test;

/** JsonObject members iterate (and serialize) in insertion order, whatever their names. */
public class JsonObjectMemberOrderTest {
  private static List<String> names(JsonObject object) {
    return new ArrayList<>(object.keySet());
  }

  @Test
  public void testDescendingNamesKeepInsertionOrder() {
    JsonObject object = new JsonObject();
    object.addProperty("c", 1);
    object.addProperty("b", 2);
    object.addProperty("a", 3);
    assertThat(names(object)).containsExactly("c", "b", "a").inOrder();
    assertThat(object.toString()).isEqualTo("{\"c\":1,\"b\":2,\"a\":3}");
  }

  @Test
  public void testMixedNamesKeepInsertionOrder() {
    String json = "{\"m\":1,\"z\":2,\"a\":3,\"q\":4,\"b\":5,\"y\":6}";
    JsonObject object = JsonParser.parseString(json).getAsJsonObject();
    assertThat(names(object)).containsExactly("m", "z", "a", "q", "b", "y").inOrder();
    assertThat(object.toString()).isEqualTo(json);
  }

  @Test
  public void testOrderAfterRemoveAndReAdd() {
    JsonObject object = new JsonObject();
    for (String name : new String[] {"k5", "k3", "k8", "k1", "k4"}) {
      object.addProperty(name, name);
    }
    object.remove("k3");
    object.addProperty("k3", "again");
    assertThat(names(object)).containsExactly("k5", "k8", "k1", "k4", "k3").inOrder();
  }

  @Test
  public void testTreeRoundTripThroughGson() {
    Gson gson = new Gson();
    String json = "{\"zeta\":{\"y\":1,\"x\":2},\"alpha\":[{\"d\":1,\"c\":2}]}";
    assertThat(gson.toJson(gson.fromJson(json, JsonElement.class))).isEqualTo(json);
  }
}
