import com.google.gson.Gson;
import com.google.gson.TypeAdapter;
import com.google.gson.reflect.TypeToken;
import java.io.IOException;
import java.lang.reflect.Type;
import java.math.BigDecimal;
import java.math.BigInteger;
import java.net.URI;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.Set;
import java.util.UUID;
import java.util.function.IntFunction;

/** Simulated typed cache service: many regions, each storing small JSON values of its own type. */
public final class RegionCacheService {
  private static final Gson GSON = new Gson();
  private static long sink;

  private static final class Region {
    final String name;
    final TypeToken<?> type;
    final IntFunction<Object> sample;

    Region(String name, Type type, IntFunction<Object> sample) {
      this.name = name;
      this.type = TypeToken.get(type);
      this.sample = sample;
    }
  }

  private static final Class<?>[] VALUE_TYPES = {
    String.class, Integer.class, Long.class, Double.class, Boolean.class, BigDecimal.class,
    BigInteger.class, UUID.class, Instant.class, LocalDate.class, LocalDateTime.class,
    Duration.class, URI.class, Short.class, Float.class, Character.class,
  };

  private static Object value(Class<?> type, int i) {
    if (type == String.class) return "v" + i;
    if (type == Integer.class) return i;
    if (type == Long.class) return 1_000_000_000L * i;
    if (type == Double.class) return i / 8.0;
    if (type == Boolean.class) return (i & 1) == 0;
    if (type == BigDecimal.class) return BigDecimal.valueOf(i, 2);
    if (type == BigInteger.class) return BigInteger.valueOf(i).shiftLeft(70);
    if (type == UUID.class) return new UUID(i, ~i);
    if (type == Instant.class) return Instant.ofEpochSecond(1_760_000_000L + i);
    if (type == LocalDate.class) return LocalDate.ofEpochDay(20_000 + i % 1000);
    if (type == LocalDateTime.class) return LocalDateTime.of(2026, 1 + i % 12, 1 + i % 28, i % 24, i % 60);
    if (type == Duration.class) return Duration.ofMillis(i * 37L);
    if (type == URI.class) return URI.create("https://svc.example/r/" + i);
    if (type == Short.class) return (short) (i % 30_000);
    if (type == Float.class) return i / 4f;
    return (char) ('a' + i % 26);
  }

  private static final Class<?>[] KEY_TYPES = {String.class, Integer.class, Long.class, UUID.class, Short.class};

  private static List<Region> regions() {
    List<Region> regions = new ArrayList<>();
    for (Class<?> k : KEY_TYPES) {
      for (Class<?> v : VALUE_TYPES) {
        String base = k.getSimpleName().toLowerCase() + "-" + v.getSimpleName().toLowerCase();
        regions.add(new Region(base, TypeToken.getParameterized(Map.class, k, v).getType(), i -> {
          Map<Object, Object> m = new LinkedHashMap<>();
          m.put(value(k, i), value(v, i));
          m.put(value(k, i + 1), value(v, i + 1));
          return m;
        }));
        regions.add(new Region(base + "-list", TypeToken.getParameterized(Map.class, k,
            TypeToken.getParameterized(List.class, v).getType()).getType(), i -> {
          Map<Object, Object> m = new LinkedHashMap<>();
          m.put(value(k, i), List.of(value(v, i), value(v, i + 2)));
          return m;
        }));
        regions.add(new Region(base + "-set", TypeToken.getParameterized(Map.class, k,
            TypeToken.getParameterized(Set.class, v).getType()).getType(), i -> {
          Map<Object, Object> m = new LinkedHashMap<>();
          Set<Object> s = new LinkedHashSet<>();
          s.add(value(v, i));
          m.put(value(k, i), s);
          return m;
        }));
        for (Class<?> k2 : KEY_TYPES) {
          regions.add(new Region(base + "-by-" + k2.getSimpleName().toLowerCase(), TypeToken.getParameterized(Map.class, k,
              TypeToken.getParameterized(Map.class, k2, v).getType()).getType(), i -> {
            Map<Object, Object> inner = new LinkedHashMap<>();
            inner.put(value(k2, i), value(v, i));
            Map<Object, Object> m = new LinkedHashMap<>();
            m.put(value(k, i), inner);
            return m;
          }));
        }
      }
      regions.add(new Region("list-" + k.getSimpleName().toLowerCase(), TypeToken.getParameterized(List.class, k).getType(),
          i -> List.of(value(k, i), value(k, i + 1))));
    }
    return regions;
  }

  public static void main(String[] args) throws IOException {
    long until = System.nanoTime() + Long.parseLong(args[1]) * 1_000_000_000L;
    List<Region> regions = regions();
    Map<String, String> store = new HashMap<>();
    Random rnd = new Random(42);
    long puts = 0;
    long gets = 0;
    do {
      for (int b = 0; b < 1000; b++) {
        Region r = regions.get(rnd.nextInt(regions.size()));
        String key = r.name + ":" + rnd.nextInt(400);
        @SuppressWarnings("unchecked")
        TypeAdapter<Object> adapter = (TypeAdapter<Object>) GSON.getAdapter(r.type);
        String json = store.get(key);
        if (json == null || rnd.nextInt(4) == 0) {
          store.put(key, adapter.toJson(r.sample.apply(rnd.nextInt(10_000))));
          puts++;
        } else {
          Object value = adapter.fromJson(json);
          sink += value == null ? 0 : 1;
          gets++;
        }
      }
    } while (System.nanoTime() < until);
    System.out.println("regions=" + regions.size() + " entries=" + store.size() + " puts=" + puts + " gets=" + gets + " hits=" + sink);
  }
}
