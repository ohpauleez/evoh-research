package com.google.gson.functional;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import java.util.List;
import org.junit.Test;

/** Fields declared in generic superclasses are deserialized with their resolved type arguments. */
public class GenericSuperclassFieldTest {
  static class Item {
    String name;
    int count;
  }

  static class Holder<T> {
    T value;
    List<T> values;
  }

  static class ForwardingHolder<E> extends Holder<E> {
    E extra;
  }

  static class ItemHolder extends ForwardingHolder<Item> {}

  static class Page<K, V> {
    K key;
    V payload;
  }

  static class NamedPage<V> extends Page<String, V> {}

  static class ItemPage extends NamedPage<Item> {}

  private final Gson gson = new Gson();

  @Test
  public void testTwoLevelGenericHierarchy() {
    ItemHolder holder =
        gson.fromJson(
            "{\"value\":{\"name\":\"a\",\"count\":1},\"values\":[{\"name\":\"b\",\"count\":2}],"
                + "\"extra\":{\"name\":\"c\",\"count\":3}}",
            ItemHolder.class);
    Item value = holder.value;
    Item first = holder.values.get(0);
    Item extra = holder.extra;
    assertThat(value.name).isEqualTo("a");
    assertThat(first.count).isEqualTo(2);
    assertThat(extra.count).isEqualTo(3);
  }

  @Test
  public void testPartiallyBoundTypeArguments() {
    ItemPage page = gson.fromJson("{\"key\":\"p1\",\"payload\":{\"name\":\"x\",\"count\":7}}", ItemPage.class);
    String key = page.key;
    Item payload = page.payload;
    assertThat(key).isEqualTo("p1");
    assertThat(payload.count).isEqualTo(7);
  }

  @Test
  public void testSerializationUnchanged() {
    ItemPage page = new ItemPage();
    page.key = "k";
    page.payload = new Item();
    page.payload.name = "n";
    page.payload.count = 1;
    assertThat(gson.toJson(page)).isEqualTo("{\"key\":\"k\",\"payload\":{\"name\":\"n\",\"count\":1}}");
  }
}
