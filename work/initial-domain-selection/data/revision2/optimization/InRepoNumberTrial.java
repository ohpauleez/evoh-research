package com.google.gson.stream;

import java.util.regex.Pattern;

/** Development-only timing/check of the pinned Gson scanner against an RFC-derived regex. */
public final class InRepoNumberTrial {
  /** No instances or mutable shared state. */
  private InRepoNumberTrial() {}

  /** Checks exact acceptance and consumes results; timing is indicative, not a speedup experiment. */
  public static void main(String[] args) {
    Pattern oracle = Pattern.compile("-?(?:0|[1-9][0-9]*)(?:\\.[0-9]+)?(?:[eE][-+]?[0-9]+)?");
    String[] corpus = {"0", "-0", "10", "123", "01", "-01", "1.2e+03", "1e", "1.", "1\u0660", "NaN", "", "+1"};
    for (String value : corpus) {
      if (JsonWriter.isValidJsonNumber(value) != oracle.matcher(value).matches()) {
        throw new AssertionError("number grammar mismatch: " + value);
      }
    }
    int checksum = 0;
    for (int i = 0; i < 10_000; i++) {
      checksum += JsonWriter.isValidJsonNumber(corpus[i % corpus.length]) ? 1 : 0;
    }
    long start = System.nanoTime();
    for (int i = 0; i < 200_000; i++) {
      checksum += JsonWriter.isValidJsonNumber(corpus[i % corpus.length]) ? 1 : 0;
    }
    long nanos = System.nanoTime() - start;
    System.out.println("{\"target\":\"Gson.JsonWriter.isValidJsonNumber\",\"cases\":13,\"calls\":200000,\"nanos\":" + nanos + ",\"checksum\":" + checksum + "}");
  }
}
