import java.nio.file.Files;
import java.nio.file.Path;
import javax.tools.ToolProvider;

public final class FieldRewriterEdgeTest {
  public static void main(String[] args) throws Exception {
    Path dir = Files.createTempDirectory("field-rewriter-");
    Path source = dir.resolve("Edge.java");
    Files.writeString(source,
        "public class Edge { public static final String A=\"old\"; "
            + "public static final String B=\"stay\"; }");
    if (ToolProvider.getSystemJavaCompiler().run(null, null, null,
        "-d", dir.toString(), source.toString()) != 0) {
      throw new AssertionError("javac failed");
    }

    byte[] original = Files.readAllBytes(dir.resolve("Edge.class"));
    byte[] snapshot = original.clone();
    byte[] first = FieldRewriter.rewrite(original, "A", "first");
    byte[] second = FieldRewriter.rewrite(first, "A", "\0 café \ud83d\ude03 \ud800");
    if (!java.util.Arrays.equals(original, snapshot)) throw new AssertionError("input mutated");

    Class<?> loaded = new ClassLoader() {
      Class<?> define(byte[] bytes) { return defineClass(null, bytes, 0, bytes.length); }
    }.define(second);
    String expected = "\0 café \ud83d\ude03 \ud800";
    if (!expected.equals(loaded.getField("A").get(null))) throw new AssertionError("modified UTF value");
    if (!"stay".equals(loaded.getField("B").get(null))) throw new AssertionError("other field changed");

    try {
      FieldRewriter.rewrite(original, "A", "x".repeat(65536));
      throw new AssertionError("oversized UTF accepted");
    } catch (IllegalArgumentException expectedFailure) {
      // Expected: modified-UTF payloads are limited to 65535 bytes.
    }
    System.out.println("EDGE_TEST_PASS");
  }
}
