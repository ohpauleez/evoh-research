package com.google.gson.internal.bind.util;

import static com.google.common.truth.Truth.assertThat;

import com.google.gson.Gson;
import java.text.ParseException;
import java.text.ParsePosition;
import java.util.Date;
import org.junit.Test;

/** ISO 8601 time zone offsets keep their minutes (+05:30, -03:30, +0545, ...). */
@SuppressWarnings({"deprecation", "JavaUtilDate"}) // ISO8601Utils is deprecated for public use
public class Iso8601OffsetMinutesTest {
  private static long millisOf(String date) throws ParseException {
    return ISO8601Utils.parse(date, new ParsePosition(0)).getTime();
  }

  @Test
  public void testHalfHourOffsets() throws ParseException {
    long utc = millisOf("2026-12-01T04:30:00Z");
    assertThat(millisOf("2026-12-01T10:00:00+05:30")).isEqualTo(utc);
    assertThat(millisOf("2026-12-01T01:00:00-03:30")).isEqualTo(utc);
    assertThat(millisOf("2026-12-01T10:00:00+0530")).isEqualTo(utc);
  }

  @Test
  public void testQuarterHourOffset() throws ParseException {
    assertThat(millisOf("2026-12-01T10:15:00+05:45")).isEqualTo(millisOf("2026-12-01T04:30:00Z"));
  }

  @Test
  public void testWholeHourOffsetsUnchanged() throws ParseException {
    long utc = millisOf("2026-12-01T04:30:00Z");
    assertThat(millisOf("2026-12-01T05:30:00+01:00")).isEqualTo(utc);
    assertThat(millisOf("2026-12-01T05:30:00+01")).isEqualTo(utc);
    assertThat(millisOf("2026-11-30T23:30:00-05:00")).isEqualTo(utc);
  }

  @Test
  public void testGsonDateWithHalfHourOffset() throws ParseException {
    Date date = new Gson().fromJson("\"2026-12-01T09:00:00+09:30\"", Date.class);
    assertThat(date.getTime()).isEqualTo(millisOf("2026-11-30T23:30:00Z"));
  }
}
