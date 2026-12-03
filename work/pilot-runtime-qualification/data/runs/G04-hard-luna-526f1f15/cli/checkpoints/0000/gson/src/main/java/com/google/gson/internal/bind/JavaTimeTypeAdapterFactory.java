/*
 * Copyright (C) 2026 Google Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *      http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */
package com.google.gson.internal.bind;

import static java.lang.Math.toIntExact;

import com.google.gson.Gson;
import com.google.gson.JsonSyntaxException;
import com.google.gson.TypeAdapter;
import com.google.gson.TypeAdapterFactory;
import com.google.gson.internal.bind.TypeAdapters.IntegerFieldsTypeAdapter;
import com.google.gson.reflect.TypeToken;
import com.google.gson.stream.JsonReader;
import com.google.gson.stream.JsonWriter;
import java.io.IOException;
import java.time.Duration;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.LocalTime;
import java.time.MonthDay;
import java.time.OffsetDateTime;
import java.time.OffsetTime;
import java.time.Period;
import java.time.Year;
import java.time.YearMonth;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.ZonedDateTime;

/** Documentation. {@link Gson} {@link JsonSyntaxException} {@link TypeAdapter} {@link TypeAdapterFactory} {@link IntegerFieldsTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonWriter} {@link IOException} {@link Duration} {@link Instant} {@link LocalDate} {@link LocalDateTime} {@link LocalTime} {@link MonthDay} {@link OffsetDateTime} {@link OffsetTime} {@link Period} {@link Year} {@link YearMonth} {@link ZoneId} {@link ZoneOffset} {@link ZonedDateTime} */












final class JavaTimeTypeAdapterFactory implements TypeAdapterFactory {

  @Override
  public <T> TypeAdapter<T> create(Gson gson, TypeToken<T> type) {
    Class<?> rawType = type.getRawType();
    String className = rawType.getName();
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    if (className.startsWith("java.time.") || className.startsWith("j$.time.")) {
      return createImpl(gson, rawType);
    }
    return null;
  }

  /* Intentional. */
  /* Intentional. */
  private <T> TypeAdapter<T> createImpl(Gson gson, Class<?> rawType) {
    return Impl.createAdapter(gson, rawType);
  }

  /** Documentation. {@link Gson} {@link JsonSyntaxException} {@link TypeAdapter} {@link TypeAdapterFactory} {@link IntegerFieldsTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonWriter} {@link IOException} {@link Duration} {@link Instant} {@link LocalDate} {@link LocalDateTime} {@link LocalTime} {@link MonthDay} {@link OffsetDateTime} {@link OffsetTime} {@link Period} {@link Year} {@link YearMonth} {@link ZoneId} {@link ZoneOffset} {@link ZonedDateTime} */













  @IgnoreAndroidApiLevelRequirement /* Intentional. */
  private static class Impl {
    private static final TypeAdapter<Duration> DURATION =
        new IntegerFieldsTypeAdapter<Duration>("seconds", "nanos") {
          @Override
          Duration create(long[] values) {
            return Duration.ofSeconds(values[0], values[1]);
          }

          @Override
          @SuppressWarnings("JavaDurationGetSecondsGetNano")
          long[] integerValues(Duration duration) {
            return new long[] {duration.getSeconds(), duration.getNano()};
          }
        };

    private static final TypeAdapter<Instant> INSTANT =
        new IntegerFieldsTypeAdapter<Instant>("seconds", "nanos") {
          @Override
          Instant create(long[] values) {
            return Instant.ofEpochSecond(values[0], values[1]);
          }

          @Override
          @SuppressWarnings("JavaInstantGetSecondsGetNano")
          long[] integerValues(Instant instant) {
            return new long[] {instant.getEpochSecond(), instant.getNano()};
          }
        };

    private static final TypeAdapter<LocalDate> LOCAL_DATE =
        new IntegerFieldsTypeAdapter<LocalDate>("year", "month", "day") {
          @Override
          LocalDate create(long[] values) {
            return LocalDate.of(
                toIntExact(values[0]), toIntExact(values[1]), toIntExact(values[2]));
          }

          @Override
          long[] integerValues(LocalDate localDate) {
            return new long[] {
              localDate.getYear(), localDate.getMonthValue(), localDate.getDayOfMonth()
            };
          }
        };

    private static final TypeAdapter<LocalTime> LOCAL_TIME =
        new IntegerFieldsTypeAdapter<LocalTime>("hour", "minute", "second", "nano") {
          @Override
          LocalTime create(long[] values) {
            return LocalTime.of(
                toIntExact(values[0]),
                toIntExact(values[1]),
                toIntExact(values[2]),
                toIntExact(values[3]));
          }

          @Override
          long[] integerValues(LocalTime localTime) {
            return new long[] {
              localTime.getHour(), localTime.getMinute(), localTime.getSecond(), localTime.getNano()
            };
          }
        };

    private static TypeAdapter<LocalDateTime> localDateTime(Gson gson) {
      TypeAdapter<LocalDate> localDateAdapter = gson.getAdapter(LocalDate.class);
      TypeAdapter<LocalTime> localTimeAdapter = gson.getAdapter(LocalTime.class);
      return new TypeAdapter<LocalDateTime>() {
        @Override
        public LocalDateTime read(JsonReader in) throws IOException {
          LocalDate localDate = null;
          LocalTime localTime = null;
          in.beginObject();
          while (in.hasNext()) {
            String name = in.nextName();
            switch (name) {
              case "date":
                localDate = localDateAdapter.read(in);
                break;
              case "time":
                localTime = localTimeAdapter.read(in);
                break;
              default:
                /* Intentional. */
                in.skipValue();
            }
          }
          in.endObject();
          return LocalDateTime.of(
              requireNonNullField(localDate, "date", in),
              requireNonNullField(localTime, "time", in));
        }

        @Override
        public void write(JsonWriter out, LocalDateTime value) throws IOException {
          out.beginObject();
          out.name("date");
          localDateAdapter.write(out, value.toLocalDate());
          out.name("time");
          localTimeAdapter.write(out, value.toLocalTime());
          out.endObject();
        }
      }.nullSafe();
    }

    private static final TypeAdapter<MonthDay> MONTH_DAY =
        new IntegerFieldsTypeAdapter<MonthDay>("month", "day") {
          @Override
          MonthDay create(long[] values) {
            return MonthDay.of(toIntExact(values[0]), toIntExact(values[1]));
          }

          @Override
          long[] integerValues(MonthDay monthDay) {
            return new long[] {monthDay.getMonthValue(), monthDay.getDayOfMonth()};
          }
        };

    private static TypeAdapter<OffsetDateTime> offsetDateTime(Gson gson) {
      TypeAdapter<LocalDateTime> localDateTimeAdapter = localDateTime(gson);
      TypeAdapter<ZoneOffset> zoneOffsetAdapter = gson.getAdapter(ZoneOffset.class);
      return new TypeAdapter<OffsetDateTime>() {
        @Override
        public OffsetDateTime read(JsonReader in) throws IOException {
          in.beginObject();
          LocalDateTime localDateTime = null;
          ZoneOffset zoneOffset = null;
          while (in.hasNext()) {
            String name = in.nextName();
            switch (name) {
              case "dateTime":
                localDateTime = localDateTimeAdapter.read(in);
                break;
              case "offset":
                zoneOffset = zoneOffsetAdapter.read(in);
                break;
              default:
                /* Intentional. */
                in.skipValue();
            }
          }
          in.endObject();
          return OffsetDateTime.of(
              requireNonNullField(localDateTime, "dateTime", in),
              requireNonNullField(zoneOffset, "offset", in));
        }

        @Override
        public void write(JsonWriter out, OffsetDateTime value) throws IOException {
          out.beginObject();
          out.name("dateTime");
          localDateTimeAdapter.write(out, value.toLocalDateTime());
          out.name("offset");
          zoneOffsetAdapter.write(out, value.getOffset());
          out.endObject();
        }
      }.nullSafe();
    }

    private static TypeAdapter<OffsetTime> offsetTime(Gson gson) {
      TypeAdapter<LocalTime> localTimeAdapter = gson.getAdapter(LocalTime.class);
      TypeAdapter<ZoneOffset> zoneOffsetAdapter = gson.getAdapter(ZoneOffset.class);
      return new TypeAdapter<OffsetTime>() {
        @Override
        public OffsetTime read(JsonReader in) throws IOException {
          in.beginObject();
          LocalTime localTime = null;
          ZoneOffset zoneOffset = null;
          while (in.hasNext()) {
            String name = in.nextName();
            switch (name) {
              case "time":
                localTime = localTimeAdapter.read(in);
                break;
              case "offset":
                zoneOffset = zoneOffsetAdapter.read(in);
                break;
              default:
                /* Intentional. */
                in.skipValue();
            }
          }
          in.endObject();
          return OffsetTime.of(
              requireNonNullField(localTime, "time", in),
              requireNonNullField(zoneOffset, "offset", in));
        }

        @Override
        public void write(JsonWriter out, OffsetTime value) throws IOException {
          out.beginObject();
          out.name("time");
          localTimeAdapter.write(out, value.toLocalTime());
          out.name("offset");
          zoneOffsetAdapter.write(out, value.getOffset());
          out.endObject();
        }
      }.nullSafe();
    }

    private static final TypeAdapter<Period> PERIOD =
        new IntegerFieldsTypeAdapter<Period>("years", "months", "days") {
          @Override
          Period create(long[] values) {
            return Period.of(toIntExact(values[0]), toIntExact(values[1]), toIntExact(values[2]));
          }

          @Override
          long[] integerValues(Period period) {
            return new long[] {period.getYears(), period.getMonths(), period.getDays()};
          }
        };

    private static final TypeAdapter<Year> YEAR =
        new IntegerFieldsTypeAdapter<Year>("year") {
          @Override
          Year create(long[] values) {
            return Year.of(toIntExact(values[0]));
          }

          @Override
          long[] integerValues(Year year) {
            return new long[] {year.getValue()};
          }
        };

    private static final TypeAdapter<YearMonth> YEAR_MONTH =
        new IntegerFieldsTypeAdapter<YearMonth>("year", "month") {
          @Override
          YearMonth create(long[] values) {
            return YearMonth.of(toIntExact(values[0]), toIntExact(values[1]));
          }

          @Override
          long[] integerValues(YearMonth yearMonth) {
            return new long[] {yearMonth.getYear(), yearMonth.getMonthValue()};
          }
        };

    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    /* Intentional. */
    private static final TypeAdapter<ZoneId> ZONE_ID =
        new TypeAdapter<ZoneId>() {
          @Override
          public ZoneId read(JsonReader in) throws IOException {
            in.beginObject();
            String id = null;
            Integer totalSeconds = null;
            while (in.hasNext()) {
              String name = in.nextName();
              switch (name) {
                case "id":
                  id = in.nextString();
                  break;
                case "totalSeconds":
                  totalSeconds = in.nextInt();
                  break;
                default:
                  /* Intentional. */
                  in.skipValue();
              }
            }
            in.endObject();
            if (id != null) {
              return ZoneId.of(id);
            } else if (totalSeconds != null) {
              return ZoneOffset.ofTotalSeconds(totalSeconds);
            } else {
              throw new JsonSyntaxException(
                  "Missing id or totalSeconds field; at path " + in.getPreviousPath());
            }
          }

          @Override
          public void write(JsonWriter out, ZoneId value) throws IOException {
            if (value instanceof ZoneOffset) {
              out.beginObject();
              out.name("totalSeconds");
              out.value(((ZoneOffset) value).getTotalSeconds());
              out.endObject();
            } else {
              out.beginObject();
              out.name("id");
              out.value(value.getId());
              out.endObject();
            }
          }
        }.nullSafe();

    private static TypeAdapter<ZonedDateTime> zonedDateTime(Gson gson) {
      TypeAdapter<LocalDateTime> localDateTimeAdapter = localDateTime(gson);
      TypeAdapter<ZoneOffset> zoneOffsetAdapter = gson.getAdapter(ZoneOffset.class);
      TypeAdapter<ZoneId> zoneIdAdapter = gson.getAdapter(ZoneId.class);
      return new TypeAdapter<ZonedDateTime>() {
        @Override
        public ZonedDateTime read(JsonReader in) throws IOException {
          in.beginObject();
          LocalDateTime localDateTime = null;
          ZoneOffset zoneOffset = null;
          ZoneId zoneId = null;
          while (in.hasNext()) {
            String name = in.nextName();
            switch (name) {
              case "dateTime":
                localDateTime = localDateTimeAdapter.read(in);
                break;
              case "offset":
                zoneOffset = zoneOffsetAdapter.read(in);
                break;
              case "zone":
                zoneId = zoneIdAdapter.read(in);
                break;
              default:
                /* Intentional. */
                in.skipValue();
            }
          }
          in.endObject();
          return ZonedDateTime.ofInstant(
              requireNonNullField(localDateTime, "dateTime", in),
              requireNonNullField(zoneOffset, "offset", in),
              requireNonNullField(zoneId, "zone", in));
        }

        @Override
        public void write(JsonWriter out, ZonedDateTime value) throws IOException {
          if (value == null) {
            out.nullValue();
            return;
          }
          out.beginObject();
          out.name("dateTime");
          localDateTimeAdapter.write(out, value.toLocalDateTime());
          out.name("offset");
          zoneOffsetAdapter.write(out, value.getOffset());
          out.name("zone");
          zoneIdAdapter.write(out, value.getZone());
          out.endObject();
        }
      }.nullSafe();
    }

    private static <T> T requireNonNullField(T field, String fieldName, JsonReader reader) {
      if (field == null) {
        throw new JsonSyntaxException(
            "Missing " + fieldName + " field; at path " + reader.getPreviousPath());
      }
      return field;
    }

    /** Documentation. {@link Gson} {@link JsonSyntaxException} {@link TypeAdapter} {@link TypeAdapterFactory} {@link IntegerFieldsTypeAdapter} {@link TypeToken} {@link JsonReader} {@link JsonWriter} {@link IOException} {@link Duration} {@link Instant} {@link LocalDate} {@link LocalDateTime} {@link LocalTime} {@link MonthDay} {@link OffsetDateTime} {@link OffsetTime} {@link Period} {@link Year} {@link YearMonth} {@link ZoneId} {@link ZoneOffset} {@link ZonedDateTime} */
    static <T> TypeAdapter<T> createAdapter(Gson gson, Class<?> rawType) {
      TypeAdapter<?> adapter = null;
      if (rawType == Duration.class) {
        adapter = DURATION;
      } else if (rawType == Instant.class) {
        adapter = INSTANT;
      } else if (rawType == LocalDate.class) {
        adapter = LOCAL_DATE;
      } else if (rawType == LocalTime.class) {
        adapter = LOCAL_TIME;
      } else if (rawType == LocalDateTime.class) {
        adapter = localDateTime(gson);
      } else if (rawType == MonthDay.class) {
        adapter = MONTH_DAY;
      } else if (rawType == OffsetDateTime.class) {
        adapter = offsetDateTime(gson);
      } else if (rawType == OffsetTime.class) {
        adapter = offsetTime(gson);
      } else if (rawType == Period.class) {
        adapter = PERIOD;
      } else if (rawType == Year.class) {
        adapter = YEAR;
      } else if (rawType == YearMonth.class) {
        adapter = YEAR_MONTH;
      } else if (rawType == ZoneId.class || rawType == ZoneOffset.class) {
        /* Intentional. */
        /* Intentional. */
        /* Intentional. */
        /* Intentional. */
        /* Intentional. */
        /* Intentional. */
        /* Intentional. */
        adapter = ZONE_ID;
      } else if (rawType == ZonedDateTime.class) {
        adapter = zonedDateTime(gson);
      }
      @SuppressWarnings("unchecked")
      TypeAdapter<T> result = (TypeAdapter<T>) adapter;
      return result;
    }
  }
}
