// Harness-owned differential fuzz driver for Gson (evoh P3 T1 worker `gson_diff_fuzz`).
//
// Compiled separately against the base and the candidate build's classes, then fed the same
// case file. Each case line is `id \t op \t utf16-hex(input)`; each output line is
// `id \t kind \t value \t error` with kind V (value), P (partial value, then an error), E (error)
// or T (timeout). Values are canonical renderings that never include identity hash codes, so a
// difference between the two runs is a behaviour difference of the code under test.
import com.google.gson.FormattingStyle;
import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonDeserializationContext;
import com.google.gson.JsonDeserializer;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParseException;
import com.google.gson.JsonParser;
import com.google.gson.JsonPrimitive;
import com.google.gson.JsonSerializationContext;
import com.google.gson.JsonSerializer;
import com.google.gson.JsonStreamParser;
import com.google.gson.LongSerializationPolicy;
import com.google.gson.Strictness;
import com.google.gson.ToNumberPolicy;
import com.google.gson.TypeAdapter;
import com.google.gson.annotations.SerializedName;
import com.google.gson.internal.LazilyParsedNumber;
import com.google.gson.internal.bind.JsonTreeReader;
import com.google.gson.internal.bind.JsonTreeWriter;
import com.google.gson.internal.bind.util.ISO8601Utils;
import com.google.gson.reflect.TypeToken;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonToken;
import com.google.gson.stream.JsonWriter;
import java.io.BufferedReader;
import java.io.BufferedWriter;
import java.io.IOException;
import java.io.Reader;
import java.io.StringReader;
import java.io.StringWriter;
import java.lang.reflect.Array;
import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.lang.reflect.Type;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.net.URI;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.text.ParsePosition;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.BitSet;
import java.util.Calendar;
import java.util.Collection;
import java.util.Comparator;
import java.util.Currency;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.LinkedList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Queue;
import java.util.Set;
import java.util.SortedMap;
import java.util.TimeZone;
import java.util.UUID;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicIntegerArray;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicLongArray;

public final class GsonFuzzDriver {
  static final int MAX_RENDER = 4000;
  static final int MAX_TOKENS = 20000;

  static final class Partial extends Exception {
    final String value;
    final Throwable error;

    Partial(String value, Throwable error) {
      this.value = value;
      this.error = error;
    }
  }

  // ------------------------------------------------------------------------------------------
  // Main loop
  // ------------------------------------------------------------------------------------------

  public static void main(String[] args) throws Exception {
    long deadline = System.currentTimeMillis() + Long.parseLong(args[2]);
    long caseTimeout = Long.parseLong(args[3]);
    ExecutorService ex = newExecutor();
    int timeouts = 0;
    try (BufferedReader in = Files.newBufferedReader(Paths.get(args[0]), StandardCharsets.UTF_8);
        BufferedWriter out = Files.newBufferedWriter(Paths.get(args[1]), StandardCharsets.UTF_8)) {
      String line;
      boolean stopped = false;
      while ((line = in.readLine()) != null) {
        if (line.isEmpty()) continue;
        if (System.currentTimeMillis() > deadline) {
          out.write("#deadline\n");
          stopped = true;
          break;
        }
        String[] f = line.split("\t", -1);
        final String op = f[1];
        final String input = unhex(f[2]);
        String kind;
        String value = "";
        String error = "";
        Future<String> fut = ex.submit(() -> runCase(op, input));
        try {
          value = fut.get(caseTimeout, TimeUnit.MILLISECONDS);
          kind = "V";
        } catch (TimeoutException te) {
          fut.cancel(true);
          ex.shutdownNow();
          ex = newExecutor();
          kind = "T";
          timeouts++;
        } catch (ExecutionException ee) {
          Throwable c = ee.getCause();
          if (c instanceof Partial) {
            Partial p = (Partial) c;
            kind = p.value.isEmpty() ? "E" : "P";
            value = p.value;
            error = renderError(p.error);
          } else {
            kind = "E";
            error = renderError(c);
          }
        }
        out.write(f[0]);
        out.write('\t');
        out.write(kind);
        out.write('\t');
        out.write(oneLine(cap(value)));
        out.write('\t');
        out.write(oneLine(cap(error)));
        out.write('\n');
        if (timeouts > 5) {
          out.write("#too-many-timeouts\n");
          stopped = true;
          break;
        }
      }
      if (!stopped) out.write("#end\n");
    }
    System.exit(0); // abandon any worker thread stuck in an endless loop
  }

  static ExecutorService newExecutor() {
    return Executors.newSingleThreadExecutor(
        r -> {
          Thread t = new Thread(null, r, "fuzz", 1L << 23);
          t.setDaemon(true);
          return t;
        });
  }

  static String runCase(String op, String s) throws Partial {
    StringBuilder sb = new StringBuilder();
    try {
      String v = dispatch(op, s, sb);
      return v != null ? v : sb.toString();
    } catch (Throwable t) {
      throw new Partial(sb.toString(), t);
    }
  }

  // ------------------------------------------------------------------------------------------
  // Dispatch
  // ------------------------------------------------------------------------------------------

  static String dispatch(String op, String s, StringBuilder sb) throws Exception {
    String[] p = op.split("\\.");
    switch (p[0]) {
      case "rd":
        return readerOp(p, s, sb);
      case "wr":
        return writerOp(p, s, sb);
      case "tw":
        return treeWriterOp(p, s, sb);
      case "tr":
        return treeOp(p, s, sb);
      case "pr":
        return primitiveOp(s, sb);
      case "gs":
        return gsonOp(p, s, sb);
      case "dt":
        return dateOp(p, s, sb);
      case "io":
        return ioOp(p, s, sb);
      default:
        throw new IllegalArgumentException("unknown op " + op);
    }
  }

  static Strictness strictness(String name) {
    switch (name) {
      case "strict":
        return Strictness.STRICT;
      case "legacy":
        return Strictness.LEGACY_STRICT;
      default:
        return Strictness.LENIENT;
    }
  }

  static JsonReader reader(String s, String st) {
    JsonReader r = new JsonReader(new StringReader(s));
    r.setStrictness(strictness(st));
    return r;
  }

  // rd.tok.<st> | rd.num.<double|long|int>.<st> | rd.skip.<2|3>.<st> | rd.path.<st>
  static String readerOp(String[] p, String s, StringBuilder sb) throws IOException {
    switch (p[1]) {
      case "tok":
        tokens(reader(s, p[2]), "str", false, 0, sb);
        break;
      case "num":
        tokens(reader(s, p[3]), p[2], false, 0, sb);
        break;
      case "skip":
        tokens(reader(s, p[3]), "str", true, Integer.parseInt(p[2]), sb);
        break;
      case "path":
        tokens(reader(s, p[2]), "str", true, 0, sb);
        break;
      default:
        throw new IllegalArgumentException(p[1]);
    }
    return null;
  }

  static void tokens(JsonReader r, String numMode, boolean paths, int skipEvery, StringBuilder sb)
      throws IOException {
    int n = 0;
    while (true) {
      JsonToken t = r.peek();
      if (t == JsonToken.END_DOCUMENT) {
        sb.append('$');
        return;
      }
      if (++n > MAX_TOKENS) {
        sb.append("...");
        return;
      }
      if (skipEvery > 0 && n % skipEvery == 0 && t != JsonToken.END_ARRAY && t != JsonToken.END_OBJECT) {
        r.skipValue();
        sb.append('~');
      } else {
        switch (t) {
          case BEGIN_ARRAY:
            r.beginArray();
            sb.append('[');
            break;
          case END_ARRAY:
            r.endArray();
            sb.append(']');
            break;
          case BEGIN_OBJECT:
            r.beginObject();
            sb.append('{');
            break;
          case END_OBJECT:
            r.endObject();
            sb.append('}');
            break;
          case NAME:
            sb.append('N').append(q(r.nextName()));
            break;
          case STRING:
          case NUMBER:
            sb.append(t == JsonToken.STRING ? 'S' : '#');
            switch (numMode) {
              case "double":
                sb.append("d:").append(r.nextDouble());
                break;
              case "long":
                sb.append("l:").append(r.nextLong());
                break;
              case "int":
                sb.append("i:").append(r.nextInt());
                break;
              default:
                sb.append(q(r.nextString()));
            }
            break;
          case BOOLEAN:
            sb.append(r.nextBoolean() ? 'T' : 'F');
            break;
          case NULL:
            r.nextNull();
            sb.append('n');
            break;
          default:
            throw new IllegalStateException(String.valueOf(t));
        }
      }
      if (paths) sb.append('@').append(r.getPath()).append('^').append(r.getPreviousPath());
      sb.append(' ');
    }
  }

  // Copies the token stream of a LENIENT reader into `w`. Numbers: lazy (value(Number) with a
  // LazilyParsedNumber), dbl (value(double) of nextDouble), lng (value(long) of nextLong) or raw
  // (jsonValue of the number text).
  static void copy(JsonReader r, JsonWriter w, String numMode) throws IOException {
    int n = 0;
    while (true) {
      JsonToken t = r.peek();
      if (t == JsonToken.END_DOCUMENT || ++n > MAX_TOKENS) return;
      switch (t) {
        case BEGIN_ARRAY:
          r.beginArray();
          w.beginArray();
          break;
        case END_ARRAY:
          r.endArray();
          w.endArray();
          break;
        case BEGIN_OBJECT:
          r.beginObject();
          w.beginObject();
          break;
        case END_OBJECT:
          r.endObject();
          w.endObject();
          break;
        case NAME:
          w.name(r.nextName());
          break;
        case STRING:
          w.value(r.nextString());
          break;
        case NUMBER:
          switch (numMode) {
            case "dbl":
              w.value(r.nextDouble());
              break;
            case "lng":
              w.value(r.nextLong());
              break;
            case "raw":
              w.jsonValue(r.nextString());
              break;
            default:
              w.value(new LazilyParsedNumber(r.nextString()));
          }
          break;
        case BOOLEAN:
          w.value(r.nextBoolean());
          break;
        case NULL:
          r.nextNull();
          w.nullValue();
          break;
        default:
          throw new IllegalStateException(String.valueOf(t));
      }
    }
  }

  static JsonWriter configure(JsonWriter w, String st, String style, String nulls, String html) {
    w.setStrictness(strictness(st));
    w.setFormattingStyle("pretty".equals(style) ? FormattingStyle.PRETTY : FormattingStyle.COMPACT);
    w.setSerializeNulls("nulls".equals(nulls));
    w.setHtmlSafe("html".equals(html));
    return w;
  }

  // wr.copy.<st>.<style>.<nulls>.<html>.<num> | wr.num.<st> | wr.str.<html>
  static String writerOp(String[] p, String s, StringBuilder sb) throws IOException {
    switch (p[1]) {
      case "copy":
        {
          StringWriter out = new StringWriter();
          JsonWriter w = configure(new JsonWriter(out), p[2], p[3], p[4], p[5]);
          try {
            copy(reader(s, "lenient"), w, p[6]);
            w.close();
          } finally {
            sb.append(out);
          }
          return null;
        }
      case "num":
        for (String m : NUM_METHODS) {
          StringWriter out = new StringWriter();
          JsonWriter w = new JsonWriter(out);
          w.setStrictness(strictness(p[2]));
          try {
            w.beginArray();
            writeNumber(w, m, s);
            w.endArray();
            w.close();
            sb.append(m).append('=').append(out).append(" ; ");
          } catch (Throwable t) {
            sb.append(m).append("!").append(renderError(t)).append(" ; ");
          }
        }
        return null;
      case "str":
        {
          StringWriter out = new StringWriter();
          JsonWriter w = new JsonWriter(out);
          w.setHtmlSafe("html".equals(p[2]));
          w.beginObject();
          w.name(s);
          w.value(s);
          w.endObject();
          w.close();
          sb.append(out);
          return null;
        }
      default:
        throw new IllegalArgumentException(p[1]);
    }
  }

  static final String[] NUM_METHODS = {"custom", "lazy", "json", "bigdec", "bigint", "double", "float", "long"};

  /** A Number whose toString is arbitrary text (JsonWriter validates it). */
  static final class TextNumber extends Number {
    final String text;

    TextNumber(String text) {
      this.text = text;
    }

    @Override
    public int intValue() {
      return 0;
    }

    @Override
    public long longValue() {
      return 0;
    }

    @Override
    public float floatValue() {
      return 0;
    }

    @Override
    public double doubleValue() {
      return 0;
    }

    @Override
    public String toString() {
      return text;
    }
  }

  static void writeNumber(JsonWriter w, String method, String s) throws IOException {
    switch (method) {
      case "custom":
        w.value(new TextNumber(s));
        break;
      case "lazy":
        w.value(new LazilyParsedNumber(s));
        break;
      case "json":
        w.jsonValue(s);
        break;
      case "bigdec":
        w.value(new BigDecimal(s.trim()));
        break;
      case "bigint":
        w.value(new BigInteger(s.trim()));
        break;
      case "double":
        w.value(Double.parseDouble(s));
        break;
      case "float":
        w.value(Float.parseFloat(s));
        break;
      case "long":
        w.value(Long.parseLong(s.trim()));
        break;
      default:
        throw new IllegalArgumentException(method);
    }
  }

  // tw.copy.<st>.<nulls> | tw.num.<st>
  static String treeWriterOp(String[] p, String s, StringBuilder sb) throws IOException {
    switch (p[1]) {
      case "copy":
        {
          JsonTreeWriter w = new JsonTreeWriter();
          w.setStrictness(strictness(p[2]));
          w.setSerializeNulls("nulls".equals(p[3]));
          copy(reader(s, "lenient"), w, "lazy");
          render(w.get(), sb);
          w.close();
          return null;
        }
      case "num":
        for (String m : NUM_METHODS) {
          JsonTreeWriter w = new JsonTreeWriter();
          w.setStrictness(strictness(p[2]));
          try {
            w.beginArray();
            writeNumber(w, m, s);
            w.endArray();
            sb.append(m).append('=');
            render(w.get(), sb);
            sb.append(" ; ");
          } catch (Throwable t) {
            sb.append(m).append("!").append(renderError(t)).append(" ; ");
          }
        }
        return null;
      default:
        throw new IllegalArgumentException(p[1]);
    }
  }

  // tr.parse | tr.strict | tr.stream | tr.reader | tr.copy
  static String treeOp(String[] p, String s, StringBuilder sb) throws IOException {
    switch (p[1]) {
      case "parse":
        {
          JsonElement e = JsonParser.parseString(s);
          render(e, sb);
          JsonElement c = e.deepCopy();
          sb.append(" | ").append(e.toString());
          sb.append(" | eq=").append(e.equals(c)).append(" h=").append(e.hashCode() == c.hashCode());
          return null;
        }
      case "strict":
        render(JsonParser.parseReader(reader(s, "strict")), sb);
        return null;
      case "stream":
        {
          JsonStreamParser sp = new JsonStreamParser(s);
          int n = 0;
          while (sp.hasNext() && n++ < 50) {
            render(sp.next(), sb);
            sb.append(" ; ");
          }
          return null;
        }
      case "reader":
        tokens(new JsonTreeReader(JsonParser.parseString(s)), "str", true, 0, sb);
        return null;
      case "readnum":
        tokens(new JsonTreeReader(JsonParser.parseString(s)), p[2], false, 0, sb);
        return null;
      default:
        throw new IllegalArgumentException(p[1]);
    }
  }

  // pr: JsonPrimitive accessors and equality over several representations of one number text.
  static String primitiveOp(String s, StringBuilder sb) {
    List<String> names = new ArrayList<>();
    List<JsonPrimitive> prims = new ArrayList<>();
    String t = s.trim();
    addPrim(names, prims, "str", () -> new JsonPrimitive(s));
    addPrim(names, prims, "lazy", () -> new JsonPrimitive(new LazilyParsedNumber(s)));
    addPrim(names, prims, "bigdec", () -> new JsonPrimitive(new BigDecimal(t)));
    addPrim(names, prims, "bigint", () -> new JsonPrimitive(new BigInteger(t)));
    addPrim(names, prims, "double", () -> new JsonPrimitive(Double.parseDouble(t)));
    addPrim(names, prims, "long", () -> new JsonPrimitive(Long.parseLong(t)));
    addPrim(names, prims, "int", () -> new JsonPrimitive(Integer.parseInt(t)));
    for (int i = 0; i < prims.size(); i++) {
      JsonPrimitive x = prims.get(i);
      sb.append(names.get(i)).append('{');
      access(sb, "num", () -> x.isNumber() ? x.getAsNumber().toString() : "-");
      access(sb, "str", () -> x.getAsString());
      access(sb, "dbl", () -> String.valueOf(x.getAsDouble()));
      access(sb, "lng", () -> String.valueOf(x.getAsLong()));
      access(sb, "int", () -> String.valueOf(x.getAsInt()));
      access(sb, "bd", () -> x.getAsBigDecimal().toString());
      access(sb, "bi", () -> x.getAsBigInteger().toString());
      access(sb, "bool", () -> String.valueOf(x.getAsBoolean()));
      sb.append("} ");
    }
    sb.append("eq:");
    for (int i = 0; i < prims.size(); i++) {
      for (int j = 0; j < prims.size(); j++) {
        boolean eq = prims.get(i).equals(prims.get(j));
        sb.append(eq ? (prims.get(i).hashCode() == prims.get(j).hashCode() ? '=' : 'h') : '.');
      }
      sb.append('/');
    }
    return null;
  }

  interface Maker {
    JsonPrimitive make() throws Exception;
  }

  interface Access {
    String get() throws Exception;
  }

  static void addPrim(List<String> names, List<JsonPrimitive> prims, String name, Maker m) {
    try {
      prims.add(m.make());
      names.add(name);
    } catch (Throwable t) {
      // the representation does not exist for this text
    }
  }

  static void access(StringBuilder sb, String name, Access a) {
    try {
      String v = a.get();
      sb.append(name).append('=').append(v).append(',');
    } catch (Throwable t) {
      sb.append(name).append('!').append(renderError(t)).append(',');
    }
  }

  // ------------------------------------------------------------------------------------------
  // Gson data binding
  // ------------------------------------------------------------------------------------------

  enum Color {
    RED,
    GREEN,
    @SerializedName("blue")
    BLUE
  }

  static final class Pojo {
    int a;
    long b;
    double c;
    String d;
    Integer e;
    List<Integer> f;
    Map<String, Double> g;
    Pojo h;
    boolean i;
    BigDecimal j;
    char k;
    int[] l;
    Color m;

    @Override
    public String toString() {
      StringBuilder sb = new StringBuilder("Pojo(");
      renderFields(this, sb, 0);
      return sb.append(')').toString();
    }
  }

  static final class Holder {
    final String v;

    Holder(String v) {
      this.v = v;
    }

    @Override
    public String toString() {
      return "Holder(" + v + ")";
    }
  }

  static final JsonDeserializer<Holder> HOLDER_DE =
      new JsonDeserializer<Holder>() {
        @Override
        public Holder deserialize(JsonElement json, Type t, JsonDeserializationContext ctx) {
          if (json.isJsonObject() && json.getAsJsonObject().has("fail")) {
            throw new JsonParseException("holder rejected");
          }
          return new Holder(json.toString());
        }
      };
  static final JsonSerializer<Holder> HOLDER_SER =
      new JsonSerializer<Holder>() {
        @Override
        public JsonElement serialize(Holder src, Type t, JsonSerializationContext ctx) {
          return new JsonPrimitive(src.v);
        }
      };

  static final Map<String, Gson> GSONS = new LinkedHashMap<>();

  static Gson gson(String cfg) {
    synchronized (GSONS) {
      Gson g = GSONS.get(cfg);
      if (g == null) {
        GsonBuilder b =
            new GsonBuilder()
                .registerTypeAdapter(Holder.class, HOLDER_DE)
                .registerTypeAdapter(Holder.class, HOLDER_SER);
        switch (cfg) {
          case "len":
            b.setStrictness(Strictness.LENIENT);
            break;
          case "str":
            b.setStrictness(Strictness.STRICT);
            break;
          case "lazy":
            b.setObjectToNumberStrategy(ToNumberPolicy.LAZILY_PARSED_NUMBER);
            break;
          case "bigd":
            b.setObjectToNumberStrategy(ToNumberPolicy.BIG_DECIMAL);
            b.setNumberToNumberStrategy(ToNumberPolicy.BIG_DECIMAL);
            break;
          case "lod":
            b.setObjectToNumberStrategy(ToNumberPolicy.LONG_OR_DOUBLE);
            break;
          case "spec":
            b.serializeSpecialFloatingPointValues();
            break;
          case "lstr":
            b.setLongSerializationPolicy(LongSerializationPolicy.STRING);
            break;
          case "pretty":
            b.setPrettyPrinting().serializeNulls();
            break;
          case "nohtml":
            b.disableHtmlEscaping();
            break;
          case "cmk":
            b.enableComplexMapKeySerialization();
            break;
          case "date":
            b.setDateFormat("yyyy-MM-dd'T'HH:mm:ss.SSSXXX");
            break;
          default:
            break;
        }
        g = b.create();
        GSONS.put(cfg, g);
      }
      return g;
    }
  }

  static final Map<String, Type> TYPES = new LinkedHashMap<>();

  static {
    TYPES.put("Object", Object.class);
    TYPES.put("String", String.class);
    TYPES.put("int", int.class);
    TYPES.put("Integer", Integer.class);
    TYPES.put("long", long.class);
    TYPES.put("double", double.class);
    TYPES.put("Double", Double.class);
    TYPES.put("float", float.class);
    TYPES.put("short", short.class);
    TYPES.put("byte", byte.class);
    TYPES.put("boolean", boolean.class);
    TYPES.put("char", char.class);
    TYPES.put("BigDecimal", BigDecimal.class);
    TYPES.put("BigInteger", BigInteger.class);
    TYPES.put("Number", Number.class);
    TYPES.put("LazilyParsedNumber", LazilyParsedNumber.class);
    TYPES.put("int[]", int[].class);
    TYPES.put("long[]", long[].class);
    TYPES.put("double[]", double[].class);
    TYPES.put("boolean[]", boolean[].class);
    TYPES.put("char[]", char[].class);
    TYPES.put("byte[]", byte[].class);
    TYPES.put("String[]", String[].class);
    TYPES.put("Object[]", Object[].class);
    TYPES.put("int[][]", int[][].class);
    TYPES.put("List<Integer>", new TypeToken<List<Integer>>() {}.getType());
    TYPES.put("List<Long>", new TypeToken<List<Long>>() {}.getType());
    TYPES.put("List<Object>", new TypeToken<List<Object>>() {}.getType());
    TYPES.put("List<String>", new TypeToken<List<String>>() {}.getType());
    TYPES.put("Set<String>", new TypeToken<Set<String>>() {}.getType());
    TYPES.put("Queue<Integer>", new TypeToken<Queue<Integer>>() {}.getType());
    TYPES.put("LinkedList<Double>", new TypeToken<LinkedList<Double>>() {}.getType());
    TYPES.put("ArrayDeque<String>", new TypeToken<ArrayDeque<String>>() {}.getType());
    TYPES.put("Collection<BigDecimal>", new TypeToken<Collection<BigDecimal>>() {}.getType());
    TYPES.put("Map<String,Object>", new TypeToken<Map<String, Object>>() {}.getType());
    TYPES.put("Map<String,Integer>", new TypeToken<Map<String, Integer>>() {}.getType());
    TYPES.put("Map<Integer,String>", new TypeToken<Map<Integer, String>>() {}.getType());
    TYPES.put("Map<Double,String>", new TypeToken<Map<Double, String>>() {}.getType());
    TYPES.put("Map<Boolean,Long>", new TypeToken<Map<Boolean, Long>>() {}.getType());
    TYPES.put("SortedMap<String,Integer>", new TypeToken<SortedMap<String, Integer>>() {}.getType());
    TYPES.put("Map<String,List<Double>>", new TypeToken<Map<String, List<Double>>>() {}.getType());
    TYPES.put("Map<List<Integer>,String>", new TypeToken<Map<List<Integer>, String>>() {}.getType());
    TYPES.put("List<Map<String,Long>>", new TypeToken<List<Map<String, Long>>>() {}.getType());
    TYPES.put("Pojo", Pojo.class);
    TYPES.put("Pojo[]", Pojo[].class);
    TYPES.put("Holder", Holder.class);
    TYPES.put("List<Holder>", new TypeToken<List<Holder>>() {}.getType());
    TYPES.put("Color", Color.class);
    TYPES.put("JsonElement", JsonElement.class);
    TYPES.put("JsonObject", JsonObject.class);
    TYPES.put("JsonArray", JsonArray.class);
    TYPES.put("JsonPrimitive", JsonPrimitive.class);
    TYPES.put("AtomicInteger", AtomicInteger.class);
    TYPES.put("AtomicLong", AtomicLong.class);
    TYPES.put("AtomicBoolean", AtomicBoolean.class);
    TYPES.put("AtomicIntegerArray", AtomicIntegerArray.class);
    TYPES.put("AtomicLongArray", AtomicLongArray.class);
    TYPES.put("BitSet", BitSet.class);
    TYPES.put("UUID", UUID.class);
    TYPES.put("Currency", Currency.class);
    TYPES.put("Locale", Locale.class);
    TYPES.put("URI", URI.class);
    TYPES.put("URL", URL.class);
    TYPES.put("StringBuilder", StringBuilder.class);
    TYPES.put("StringBuffer", StringBuffer.class);
    TYPES.put("Calendar", Calendar.class);
    TYPES.put("Date", Date.class);
    TYPES.put("Character", Character.class);
  }

  static Type type(String name) {
    Type t = TYPES.get(name);
    if (t == null) throw new IllegalArgumentException("type " + name);
    return t;
  }

  // gs.from.<cfg>.<Type> | gs.rt.<cfg>.<Type> | gs.tree.<cfg>.<Type> | gs.str.<cfg> |
  // gs.num.<cfg> | gs.holder.<cfg>
  static String gsonOp(String[] p, String s, StringBuilder sb) throws IOException {
    Gson g = gson(p[2]);
    String typeName = p.length > 3 ? String.join(".", Arrays.copyOfRange(p, 3, p.length)) : "";
    switch (p[1]) {
      case "from":
        ro(g.fromJson(s, type(typeName)), sb, 0);
        return null;
      case "rt":
        {
          Object o = g.fromJson(s, type(typeName));
          ro(o, sb, 0);
          sb.append(" => ").append(g.toJson(o, type(typeName)));
          return null;
        }
      case "tree":
        {
          JsonElement e = g.toJsonTree(g.fromJson(s, type(typeName)), type(typeName));
          render(e, sb);
          sb.append(" <= ");
          ro(g.fromJson(e, type(typeName)), sb, 0);
          return null;
        }
      case "str":
        sb.append(g.toJson(s)).append(" ; ").append(g.toJson(new StringBuilder(s)));
        if (!s.isEmpty()) sb.append(" ; ").append(g.toJson(s.charAt(0)));
        sb.append(" ; ").append(g.toJson(singletonMap(s, s)));
        return null;
      case "num":
        {
          String t = s.trim();
          numTo(sb, g, "bigdec", () -> new BigDecimal(t));
          numTo(sb, g, "bigint", () -> new BigInteger(t));
          numTo(sb, g, "double", () -> Double.valueOf(t));
          numTo(sb, g, "float", () -> Float.valueOf(t));
          numTo(sb, g, "long", () -> Long.valueOf(t));
          numTo(sb, g, "int", () -> Integer.valueOf(t));
          numTo(sb, g, "short", () -> Short.valueOf(t));
          numTo(sb, g, "byte", () -> Byte.valueOf(t));
          numTo(sb, g, "lazy", () -> new LazilyParsedNumber(s));
          numTo(sb, g, "atomic", () -> new AtomicLong(Long.parseLong(t)));
          return null;
        }
      case "holder":
        {
          Holder h = g.fromJson(s, Holder.class);
          ro(h, sb, 0);
          sb.append(" => ").append(g.toJson(h, Holder.class));
          sb.append(" tree=");
          render(g.toJsonTree(h, Holder.class), sb);
          return null;
        }
      default:
        throw new IllegalArgumentException(p[1]);
    }
  }

  static Map<String, String> singletonMap(String k, String v) {
    Map<String, String> m = new LinkedHashMap<>();
    m.put(k, v);
    return m;
  }

  interface NumMaker {
    Object make() throws Exception;
  }

  static void numTo(StringBuilder sb, Gson g, String name, NumMaker m) {
    Object n;
    try {
      n = m.make();
    } catch (Throwable t) {
      return;
    }
    sb.append(name).append('=');
    try {
      sb.append(g.toJson(n));
      sb.append(" tree=");
      render(g.toJsonTree(n), sb);
    } catch (Throwable t) {
      sb.append('!').append(renderError(t));
    }
    sb.append(" ; ");
  }

  // ------------------------------------------------------------------------------------------
  // Dates and I/O failures
  // ------------------------------------------------------------------------------------------

  // dt.iso | dt.gson.<cfg> | dt.millis.<cfg>
  static String dateOp(String[] p, String s, StringBuilder sb) throws Exception {
    switch (p[1]) {
      case "iso":
        {
          ParsePosition pos = new ParsePosition(0);
          Date d = ISO8601Utils.parse(s, pos);
          sb.append(d.getTime()).append(" pos=").append(pos.getIndex());
          sb.append(" fmt=").append(ISO8601Utils.format(d, true, TimeZone.getTimeZone("UTC")));
          sb.append(" fmt2=").append(ISO8601Utils.format(d, false, TimeZone.getTimeZone("GMT+05:30")));
          return null;
        }
      case "gson":
        {
          Gson g = gson(p[2]);
          Date d = g.fromJson(g.toJson(s), Date.class);
          sb.append(d == null ? "null" : String.valueOf(d.getTime()));
          if (d != null) sb.append(" => ").append(g.toJson(d));
          return null;
        }
      case "millis":
        {
          Gson g = gson(p[2]);
          Date d = new Date(Long.parseLong(s.trim()));
          String json = g.toJson(d);
          sb.append(json).append(" <= ");
          Date back = g.fromJson(json, Date.class);
          sb.append(back == null ? "null" : String.valueOf(back.getTime()));
          return null;
        }
      default:
        throw new IllegalArgumentException(p[1]);
    }
  }

  /** Returns the text, then throws IOException once `failAt` characters were read. */
  static final class FailingReader extends Reader {
    final String text;
    final int failAt;
    int pos;

    FailingReader(String text, int failAt) {
      this.text = text;
      this.failAt = failAt;
    }

    @Override
    public int read(char[] buf, int off, int len) throws IOException {
      if (pos >= failAt) throw new IOException("fuzz-io");
      int n = Math.min(len, Math.min(failAt, text.length()) - pos);
      if (n <= 0) {
        if (pos >= text.length()) return -1;
        throw new IOException("fuzz-io");
      }
      text.getChars(pos, pos + n, buf, off);
      pos += n;
      return n;
    }

    @Override
    public void close() {}
  }

  // io.<api>: the reader fails halfway through the input
  static String ioOp(String[] p, String s, StringBuilder sb) throws Exception {
    Reader r = new FailingReader(s, s.length() / 2);
    Gson g = gson("def");
    switch (p[1]) {
      case "parser":
        render(JsonParser.parseReader(r), sb);
        return null;
      case "object":
        ro(g.fromJson(r, Object.class), sb, 0);
        return null;
      case "element":
        render(g.fromJson(r, JsonElement.class), sb);
        return null;
      case "holder":
        ro(g.fromJson(r, Holder.class), sb, 0);
        return null;
      case "adapter":
        {
          TypeAdapter<Holder> a = g.getAdapter(Holder.class);
          ro(a.read(new JsonReader(r)), sb, 0);
          return null;
        }
      case "elemadapter":
        render(g.getAdapter(JsonElement.class).read(new JsonReader(r)), sb);
        return null;
      case "stream":
        {
          JsonStreamParser sp = new JsonStreamParser(r);
          int n = 0;
          while (sp.hasNext() && n++ < 20) {
            render(sp.next(), sb);
            sb.append(" ; ");
          }
          return null;
        }
      case "pojo":
        ro(g.fromJson(r, Pojo.class), sb, 0);
        return null;
      default:
        throw new IllegalArgumentException(p[1]);
    }
  }

  // ------------------------------------------------------------------------------------------
  // Rendering
  // ------------------------------------------------------------------------------------------

  static void render(JsonElement e, StringBuilder sb) {
    renderDepth(e, sb, 0);
  }

  static void renderDepth(JsonElement e, StringBuilder sb, int depth) {
    if (depth > 600) {
      sb.append('…');
      return;
    }
    if (e == null) {
      sb.append("null!");
    } else if (e.isJsonNull()) {
      sb.append('n');
    } else if (e.isJsonPrimitive()) {
      JsonPrimitive p = e.getAsJsonPrimitive();
      if (p.isBoolean()) sb.append(p.getAsBoolean() ? 'T' : 'F');
      else if (p.isNumber())
        sb.append('#').append(p.getAsNumber().getClass().getSimpleName()).append(':').append(p.getAsNumber());
      else sb.append(q(p.getAsString()));
    } else if (e.isJsonArray()) {
      sb.append('[');
      for (JsonElement x : e.getAsJsonArray()) {
        renderDepth(x, sb, depth + 1);
        sb.append(',');
      }
      sb.append(']');
    } else {
      sb.append('{');
      for (Map.Entry<String, JsonElement> en : e.getAsJsonObject().entrySet()) {
        sb.append(q(en.getKey())).append(':');
        renderDepth(en.getValue(), sb, depth + 1);
        sb.append(',');
      }
      sb.append('}');
    }
  }

  static void ro(Object o, StringBuilder sb, int depth) {
    if (depth > 600) {
      sb.append('…');
      return;
    }
    if (o == null) {
      sb.append("null");
      return;
    }
    Class<?> c = o.getClass();
    if (o instanceof String) {
      sb.append(q((String) o));
    } else if (o instanceof Number || o instanceof Boolean || o instanceof Character) {
      sb.append(c.getSimpleName()).append(':').append(o);
    } else if (o instanceof JsonElement) {
      sb.append("J:");
      render((JsonElement) o, sb);
    } else if (o instanceof Map) {
      sb.append(c.getSimpleName()).append('{');
      for (Map.Entry<?, ?> en : ((Map<?, ?>) o).entrySet()) {
        ro(en.getKey(), sb, depth + 1);
        sb.append('=');
        ro(en.getValue(), sb, depth + 1);
        sb.append(',');
      }
      sb.append('}');
    } else if (o instanceof Collection) {
      sb.append(c.getSimpleName()).append('[');
      for (Object x : (Collection<?>) o) {
        ro(x, sb, depth + 1);
        sb.append(',');
      }
      sb.append(']');
    } else if (c.isArray()) {
      sb.append(c.getComponentType().getSimpleName()).append("[]{");
      int n = Array.getLength(o);
      for (int i = 0; i < n; i++) {
        ro(Array.get(o, i), sb, depth + 1);
        sb.append(',');
      }
      sb.append('}');
    } else if (o instanceof Date) {
      sb.append(c.getSimpleName()).append(':').append(((Date) o).getTime());
    } else if (o instanceof Calendar) {
      Calendar cal = (Calendar) o;
      sb.append(c.getSimpleName()).append(':').append(cal.getTimeInMillis()).append(cal.getTimeZone().getID());
    } else if (o instanceof URL) {
      sb.append("URL:").append(q(((URL) o).toExternalForm()));
    } else if (o instanceof Pojo || o instanceof Holder || o instanceof Enum || o instanceof BitSet
        || o instanceof AtomicIntegerArray || o instanceof AtomicLongArray || o instanceof UUID
        || o instanceof Currency || o instanceof Locale || o instanceof URI || o instanceof CharSequence) {
      sb.append(c.getSimpleName()).append(':').append(q(o.toString()));
    } else {
      sb.append("obj:").append(c.getName());
    }
  }

  static void renderFields(Object o, StringBuilder sb, int depth) {
    Field[] fields = o.getClass().getDeclaredFields();
    Arrays.sort(fields, Comparator.comparing(Field::getName));
    for (Field f : fields) {
      if (Modifier.isStatic(f.getModifiers()) || f.isSynthetic()) continue;
      try {
        f.setAccessible(true);
        sb.append(f.getName()).append('=');
        ro(f.get(o), sb, depth + 1);
        sb.append(',');
      } catch (Exception e) {
        sb.append('?');
      }
    }
  }

  static String renderError(Throwable t) {
    StringBuilder sb = new StringBuilder();
    Throwable c = t;
    for (int i = 0; c != null && i < 4; i++, c = c.getCause()) {
      if (i > 0) sb.append("<-");
      sb.append(c.getClass().getName());
      if (c.getCause() == c) break;
    }
    sb.append('|').append(t.getMessage());
    return sb.toString();
  }

  static String q(String s) {
    StringBuilder sb = new StringBuilder(s.length() + 2).append('"');
    for (int i = 0; i < s.length(); i++) {
      char ch = s.charAt(i);
      if (ch == '"' || ch == '\\') sb.append('\\').append(ch);
      else if (ch < 0x20 || ch > 0x7e) sb.append(String.format("\\u%04x", (int) ch));
      else sb.append(ch);
    }
    return sb.append('"').toString();
  }

  static String cap(String s) {
    if (s == null) return "null";
    if (s.length() <= MAX_RENDER) return s;
    return s.substring(0, MAX_RENDER) + "…#" + Integer.toHexString(s.hashCode()) + "/" + s.length();
  }

  static String oneLine(String s) {
    StringBuilder sb = new StringBuilder(s.length());
    for (int i = 0; i < s.length(); i++) {
      char ch = s.charAt(i);
      if (ch == '\\') sb.append("\\\\");
      else if (ch == '\t') sb.append("\\t");
      else if (ch == '\n') sb.append("\\n");
      else if (ch == '\r') sb.append("\\r");
      else if (ch < 0x20 || ch > 0x7e) sb.append(String.format("\\u%04x", (int) ch));
      else sb.append(ch);
    }
    return sb.toString();
  }

  static String unhex(String h) {
    char[] out = new char[h.length() / 4];
    for (int i = 0; i < out.length; i++) out[i] = (char) Integer.parseInt(h.substring(4 * i, 4 * i + 4), 16);
    return new String(out);
  }
}
