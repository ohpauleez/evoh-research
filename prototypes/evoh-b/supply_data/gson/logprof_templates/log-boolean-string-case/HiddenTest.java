package com.google.gson.functional;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import org.junit.Test;

/** Booleans given as JSON strings are parsed case-insensitively, like Boolean.parseBoolean. */
public class BooleanFromStringTest {
  static class Flags {
    Boolean sso;
    boolean audit;
  }

  private final Gson gson = new Gson();

  @Test
  public void testStringBooleansIgnoreCase() {
    assertThat(gson.fromJson("\"TRUE\"", Boolean.class)).isTrue();
    assertThat(gson.fromJson("\"True\"", boolean.class)).isTrue();
    assertThat(gson.fromJson("\"tRuE\"", Boolean.class)).isTrue();
  }

  @Test
  public void testStringBooleansInFields() {
    Flags flags = gson.fromJson("{\"sso\":\"TRUE\",\"audit\":\"True\"}", Flags.class);
    assertThat(flags.sso).isTrue();
    assertThat(flags.audit).isTrue();
  }

  @Test
  public void testOtherStringsAreFalse() {
    assertThat(gson.fromJson("\"false\"", Boolean.class)).isFalse();
    assertThat(gson.fromJson("\"yes\"", Boolean.class)).isFalse();
    assertThat(gson.fromJson("true", Boolean.class)).isTrue();
  }
}
