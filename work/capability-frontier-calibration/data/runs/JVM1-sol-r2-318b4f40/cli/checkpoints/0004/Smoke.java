import java.nio.file.*;
import javax.tools.ToolProvider;
public class Smoke {
 public static void main(String[] args) throws Exception {
  Path dir=Files.createTempDirectory("smoke-"); Path src=dir.resolve("Example.java");
  Files.writeString(src,"public class Example { public static final String VALUE=\"before\"; }");
  if(ToolProvider.getSystemJavaCompiler().run(null,null,null,"-d",dir.toString(),src.toString())!=0) throw new AssertionError();
  byte[] result=FieldRewriter.rewrite(Files.readAllBytes(dir.resolve("Example.class")),"VALUE","after");
  class Loader extends ClassLoader { Class<?> load(){return defineClass(null,result,0,result.length);} }
  if(!"after".equals(new Loader().load().getField("VALUE").get(null))) throw new AssertionError();
  System.out.println("PUBLIC_SMOKE_PASS");
 }
}
