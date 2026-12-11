package com.google.gson.functional;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.ToNumberPolicy;
import java.util.List;
import java.util.Map;
import org.junit.Test;

/** By default, JSON numbers deserialized as {@code Object} become {@code Double} values. */
public class ObjectNumberDefaultsTest {
  private final Gson gson = new Gson();

  @Test
  public void testNumbersInUntypedMapsAreDoubles() {
    Map<?, ?> map = gson.fromJson("{\"a\":1,\"b\":2.5,\"c\":-3e2}", Map.class);
    assertThat(map.get("a")).isEqualTo(1.0);
    assertThat(map.get("b")).isEqualTo(2.5);
    assertThat(map.get("c")).isEqualTo(-300.0);
  }

  @Test
  public void testNumbersInUntypedListsAreDoubles() {
    List<?> list = gson.fromJson("[1, 2, {\"n\": 3}]", List.class);
    assertThat(list.get(0)).isInstanceOf(Double.class);
    assertThat(((Map<?, ?>) list.get(2)).get("n")).isEqualTo(3.0);
  }

  @Test
  public void testTopLevelObjectNumber() {
    assertThat(gson.fromJson("42", Object.class)).isEqualTo(42.0);
  }

  @Test
  public void testExplicitPolicyStillHonored() {
    Gson lazy = new GsonBuilder().setObjectToNumberStrategy(ToNumberPolicy.LONG_OR_DOUBLE).create();
    assertThat(lazy.fromJson("42", Object.class)).isEqualTo(42L);
  }
}
