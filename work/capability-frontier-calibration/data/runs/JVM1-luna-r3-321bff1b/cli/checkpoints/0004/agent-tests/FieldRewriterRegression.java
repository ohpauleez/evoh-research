import java.nio.file.Files;
import java.nio.file.Path;
import javax.tools.ToolProvider;

public final class FieldRewriterRegression {
  private static final String ORIGINAL = "a\u0000😀z";

  public static void main(String[] args) throws Exception {
    Path dir = Files.createTempDirectory("field-rewriter-");
    Path source = dir.resolve("Fixture.java");
    Files.writeString(source,
        "public class Fixture {"
            + " public static final String FIRST = \"a\\u0000😀z\";"
            + " public static final String SECOND = \"a\\u0000😀z\";"
            + " public static final String NON_CONSTANT = System.getProperty(\"unused\");"
            + "}");
    if (ToolProvider.getSystemJavaCompiler().run(
        null, null, null, "-d", dir.toString(), source.toString()) != 0) {
      throw new AssertionError("fixture compilation failed");
    }

    byte[] original = Files.readAllBytes(dir.resolve("Fixture.class"));
    byte[] first = FieldRewriter.rewrite(original, "FIRST", "new\u0000😀value");
    if (first == original || !java.util.Arrays.equals(original,
        Files.readAllBytes(dir.resolve("Fixture.class")))) {
      throw new AssertionError("rewrite reused or mutated input");
    }
    Class<?> rewritten = new Loader(first).load();
    equal("new\u0000😀value", rewritten.getField("FIRST").get(null));
    equal(ORIGINAL, rewritten.getField("SECOND").get(null));

    byte[] repeated = FieldRewriter.rewrite(first, "FIRST", "again\u0000");
    Class<?> rewrittenAgain = new Loader(repeated).load();
    equal("again\u0000", rewrittenAgain.getField("FIRST").get(null));
    equal(ORIGINAL, rewrittenAgain.getField("SECOND").get(null));

    expectIllegal(() -> FieldRewriter.rewrite(original, "MISSING", "x"));
    expectIllegal(() -> FieldRewriter.rewrite(original, "NON_CONSTANT", "x"));
    expectIllegal(() -> FieldRewriter.rewrite(original, "FIRST", "\u0000".repeat(32768)));
    expectIllegal(() -> FieldRewriter.rewrite(new byte[16 * 1024 * 1024 + 1], "FIRST", "x"));
    expectIllegal(() -> FieldRewriter.rewrite(java.util.Arrays.copyOf(original, original.length - 1),
        "FIRST", "x"));
    System.out.println("FIELD_REWRITER_REGRESSION_PASS");
  }

  private static final class Loader extends ClassLoader {
    private final byte[] bytes;
    Loader(byte[] bytes) { this.bytes = bytes; }
    Class<?> load() { return defineClass(null, bytes, 0, bytes.length); }
  }

  private static void equal(Object expected, Object actual) {
    if (!expected.equals(actual)) throw new AssertionError(expected + " != " + actual);
  }

  private static void expectIllegal(Runnable action) {
    try {
      action.run();
      throw new AssertionError("expected IllegalArgumentException");
    } catch (IllegalArgumentException expected) {
      // Expected rejection.
    }
  }
}
