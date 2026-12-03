package com.google.gson.stream;

import com.google.gson.Strictness;

/** Project-authored epoch-2 caller policy; callers own a non-null reader. */
public final class PilotReaderPolicy {
  /** Utility class; no instances or retained state. */
  private PilotReaderPolicy() {}

  /** True requires RFC mode; false preserves legacy compatibility; modifies only reader policy. */
  public static void configure(JsonReader reader, boolean requireRfc8259) {
    reader.setStrictness(requireRfc8259 ? Strictness.STRICT : Strictness.LEGACY_STRICT);
  }
}
