package com.google.gson.internal.bind.util;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import java.text.ParseException;
import java.text.ParsePosition;
import java.util.Date;
import org.junit.Test;

/** ISO 8601 fractions of a second with 1, 2 or 3 digits are tenths, hundredths and milliseconds. */
@SuppressWarnings({"deprecation", "JavaUtilDate"}) // ISO8601Utils is deprecated for public use
public class Iso8601FractionDigitsTest {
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
    Date date = new Gson().fromJson("\"2026-11-30T10:15:30.47Z\"", Date.class);
    assertThat(date.getTime() - millisOf("2026-11-30T10:15:30Z")).isEqualTo(470);
  }
}
