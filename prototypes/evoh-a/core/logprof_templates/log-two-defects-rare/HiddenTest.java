package com.google.gson.functional;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import com.google.gson.annotations.SerializedName;
import com.google.gson.internal.bind.util.ISO8601Utils;
import com.google.gson.reflect.TypeToken;
import java.text.ParseException;
import java.text.ParsePosition;
import java.util.Date;
import java.util.Map;
import org.junit.Test;

/**
 * Feed records: ISO 8601 fractions of a second with 1, 2 or 3 digits, and enum constants read by
 * their {@code @SerializedName} alternate names.
 */
@SuppressWarnings({"deprecation", "JavaUtilDate"}) // ISO8601Utils is deprecated for public use
public class FeedRecordMappingTest {
  private enum Status {
    @SerializedName("settled")
    SETTLED,
    @SerializedName(
        value = "refunded",
        alternate = {"reversed", "refund"})
    REFUNDED,
    @SerializedName(value = "chargeback", alternate = "cb")
    CHARGEBACK
  }

  private static final class FeedRecord {
    Status status;
    Date at;
  }

  private final Gson gson = new Gson();

  private static long millisOf(String date) throws ParseException {
    return ISO8601Utils.parse(date, new ParsePosition(0)).getTime();
  }

  @Test
  public void testTwoDigitFraction() throws ParseException {
    long base = millisOf("2026-11-30T10:15:30Z");
    assertThat(millisOf("2026-11-30T10:15:30.12Z") - base).isEqualTo(120);
    assertThat(millisOf("2026-11-30T10:15:30.05Z") - base).isEqualTo(50);
    assertThat(millisOf("2026-11-30T10:15:30.99+01:00") - millisOf("2026-11-30T10:15:30+01:00"))
        .isEqualTo(990);
  }

  @Test
  public void testOneAndThreeDigitFractions() throws ParseException {
    long base = millisOf("2026-11-30T10:15:30Z");
    assertThat(millisOf("2026-11-30T10:15:30.1Z") - base).isEqualTo(100);
    assertThat(millisOf("2026-11-30T10:15:30.123Z") - base).isEqualTo(123);
    assertThat(millisOf("2026-11-30T10:15:30.1239Z") - base).isEqualTo(123);
  }

  @Test
  public void testGsonDateWithTwoDigitFraction() throws ParseException {
    Date date = gson.fromJson("\"2026-11-30T10:15:30.47Z\"", Date.class);
    assertThat(date.getTime() - millisOf("2026-11-30T10:15:30Z")).isEqualTo(470);
  }

  @Test
  public void testEnumAlternateNames() {
    assertThat(gson.fromJson("\"reversed\"", Status.class)).isEqualTo(Status.REFUNDED);
    assertThat(gson.fromJson("\"refund\"", Status.class)).isEqualTo(Status.REFUNDED);
    assertThat(gson.fromJson("\"cb\"", Status.class)).isEqualTo(Status.CHARGEBACK);
    assertThat(gson.fromJson("\"refunded\"", Status.class)).isEqualTo(Status.REFUNDED);
    assertThat(gson.fromJson("\"settled\"", Status.class)).isEqualTo(Status.SETTLED);
    assertThat(gson.fromJson("\"unknown\"", Status.class)).isNull();
    assertThat(gson.toJson(Status.REFUNDED)).isEqualTo("\"refunded\"");
    assertThat(gson.toJson(Status.CHARGEBACK)).isEqualTo("\"chargeback\"");
  }

  @Test
  public void testEnumAlternateNamesInFieldsAndMapKeys() throws ParseException {
    FeedRecord record = gson.fromJson("{\"status\":\"cb\",\"at\":\"2026-11-30T10:15:30Z\"}", FeedRecord.class);
    assertThat(record.status).isEqualTo(Status.CHARGEBACK);
    assertThat(record.at.getTime()).isEqualTo(millisOf("2026-11-30T10:15:30Z"));

    Map<Status, Integer> counts =
        gson.fromJson("{\"settled\":5,\"reversed\":2}", new TypeToken<Map<Status, Integer>>() {}.getType());
    assertThat(counts).containsExactly(Status.SETTLED, 5, Status.REFUNDED, 2);
  }
}
