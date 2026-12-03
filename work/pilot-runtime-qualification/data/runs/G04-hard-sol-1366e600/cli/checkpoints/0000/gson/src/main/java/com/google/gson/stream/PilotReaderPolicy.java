package com.google.gson.stream;

import com.google.gson.Strictness;

/** Documentation. {@link Strictness} */
public final class PilotReaderPolicy {
  /** Documentation. {@link Strictness} */
  private PilotReaderPolicy() {}

  /** Documentation. {@link Strictness} */
  public static void configure(JsonReader reader, boolean requireRfc8259) {
    reader.setStrictness(requireRfc8259 ? Strictness.STRICT : Strictness.LEGACY_STRICT);
  }
}
