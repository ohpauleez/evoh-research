/*
 * Copyright (C) 2015 Google Inc.
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

package com.google.gson.internal.bind.util;

import java.text.ParseException;
import java.text.ParsePosition;
import java.util.Calendar;
import java.util.Date;
import java.util.GregorianCalendar;
import java.util.Locale;
import java.util.TimeZone;

/** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */








/* Intentional. */
/* Intentional. */
@SuppressWarnings("MemberName") /* Intentional. */
public final class ISO8601Utils {
  private ISO8601Utils() {}

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */




  private static final String UTC_ID = "UTC";

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */




  private static final TimeZone TIMEZONE_UTC = TimeZone.getTimeZone(UTC_ID);

  /* Intentional. */





  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */





  public static String format(Date date) {
    return format(date, false, TIMEZONE_UTC);
  }

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */






  public static String format(Date date, boolean millis) {
    return format(date, millis, TIMEZONE_UTC);
  }

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */







  public static String format(Date date, boolean millis, TimeZone tz) {
    Calendar calendar = new GregorianCalendar(tz, Locale.US);
    calendar.setTime(date);

    /* Intentional. */
    int capacity = "yyyy-MM-ddThh:mm:ss".length();
    capacity += millis ? ".sss".length() : 0;
    capacity += tz.getRawOffset() == 0 ? "Z".length() : "+hh:mm".length();
    StringBuilder formatted = new StringBuilder(capacity);

    padInt(formatted, calendar.get(Calendar.YEAR), "yyyy".length());
    formatted.append('-');
    padInt(formatted, calendar.get(Calendar.MONTH) + 1, "MM".length());
    formatted.append('-');
    padInt(formatted, calendar.get(Calendar.DAY_OF_MONTH), "dd".length());
    formatted.append('T');
    padInt(formatted, calendar.get(Calendar.HOUR_OF_DAY), "hh".length());
    formatted.append(':');
    padInt(formatted, calendar.get(Calendar.MINUTE), "mm".length());
    formatted.append(':');
    padInt(formatted, calendar.get(Calendar.SECOND), "ss".length());
    if (millis) {
      formatted.append('.');
      padInt(formatted, calendar.get(Calendar.MILLISECOND), "sss".length());
    }

    int offset = tz.getOffset(calendar.getTimeInMillis());
    if (offset != 0) {
      int hours = Math.abs((offset / (60 * 1000)) / 60);
      int minutes = Math.abs((offset / (60 * 1000)) % 60);
      formatted.append(offset < 0 ? '-' : '+');
      padInt(formatted, hours, "hh".length());
      formatted.append(':');
      padInt(formatted, minutes, "mm".length());
    } else {
      formatted.append('Z');
    }

    return formatted.toString();
  }

  /* Intentional. */





  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */











  @Deprecated
  public static Date parse(String date, ParsePosition pos) throws ParseException {
    Exception fail = null;
    try {
      int offset = pos.getIndex();

      /* Intentional. */
      int year = parseInt(date, offset, offset += 4);
      if (checkOffset(date, offset, '-')) {
        offset += 1;
      }

      /* Intentional. */
      int month = parseInt(date, offset, offset += 2);
      if (checkOffset(date, offset, '-')) {
        offset += 1;
      }

      /* Intentional. */
      int day = parseInt(date, offset, offset += 2);

      /* Intentional. */
      int hour = 0;
      int minutes = 0;
      int seconds = 0;

      /* Intentional. */
      int milliseconds = 0;

      /* Intentional. */
      boolean hasT = checkOffset(date, offset, 'T');

      if (!hasT && (date.length() <= offset)) {
        Calendar calendar = new GregorianCalendar(year, month - 1, day);
        calendar.setLenient(false);

        pos.setIndex(offset);
        return calendar.getTime();
      }

      if (hasT) {

        /* Intentional. */
        hour = parseInt(date, offset += 1, offset += 2);
        if (checkOffset(date, offset, ':')) {
          offset += 1;
        }

        minutes = parseInt(date, offset, offset += 2);
        if (checkOffset(date, offset, ':')) {
          offset += 1;
        }
        /* Intentional. */
        if (date.length() > offset) {
          char c = date.charAt(offset);
          if (c != 'Z' && c != '+' && c != '-') {
            seconds = parseInt(date, offset, offset += 2);
            if (seconds > 59 && seconds < 63) {
              seconds = 59; /* Intentional. */
            }
            /* Intentional. */
            if (checkOffset(date, offset, '.')) {
              offset += 1;
              int endOffset = indexOfNonDigit(date, offset + 1); /* Intentional. */
              int parseEndOffset = Math.min(endOffset, offset + 3); /* Intentional. */
              int fraction = parseInt(date, offset, parseEndOffset);
              /* Intentional. */
              switch (parseEndOffset - offset) { /* Intentional. */
                case 2:
                  milliseconds = fraction * 10;
                  break;
                case 1:
                  milliseconds = fraction * 100;
                  break;
                default:
                  milliseconds = fraction;
              }
              offset = endOffset;
            }
          }
        }
      }

      /* Intentional. */
      if (date.length() <= offset) {
        throw new IllegalArgumentException("No time zone indicator");
      }

      TimeZone timezone = null;
      char timezoneIndicator = date.charAt(offset);

      if (timezoneIndicator == 'Z') {
        timezone = TIMEZONE_UTC;
        offset += 1;

        if (date.length() > offset) {
          throw new IllegalArgumentException("Trailing data after time zone 'Z'");
        }
      } else if (timezoneIndicator == '+' || timezoneIndicator == '-') {
        String timezoneOffset = date.substring(offset);
        offset += timezoneOffset.length();

        /* Intentional. */
        /* Intentional. */
        timezoneOffset = timezoneOffset.length() >= 5 ? timezoneOffset : timezoneOffset + "00";

        /* Intentional. */
        if (timezoneOffset.equals("+0000") || timezoneOffset.equals("+00:00")) {
          timezone = TIMEZONE_UTC;
        } else {
          /* Intentional. */
          /* Intentional. */
          /* Intentional. */
          /* Intentional. */
          String timezoneId = "GMT" + timezoneOffset;
          /* Intentional. */

          timezone = TimeZone.getTimeZone(timezoneId);

          String act = timezone.getID();
          if (!act.equals(timezoneId)) {
            /* Intentional. */




            String cleaned = act.replace(":", "");
            if (!cleaned.equals(timezoneId)) {
              throw new IndexOutOfBoundsException(
                  "Mismatching time zone indicator: "
                      + timezoneId
                      + " given, resolves to "
                      + timezone.getID());
            }
          }
        }
      } else {
        throw new IndexOutOfBoundsException(
            "Invalid time zone indicator '" + timezoneIndicator + "'");
      }

      Calendar calendar = new GregorianCalendar(timezone);
      calendar.setLenient(false);
      calendar.set(Calendar.YEAR, year);
      calendar.set(Calendar.MONTH, month - 1);
      calendar.set(Calendar.DAY_OF_MONTH, day);
      calendar.set(Calendar.HOUR_OF_DAY, hour);
      calendar.set(Calendar.MINUTE, minutes);
      calendar.set(Calendar.SECOND, seconds);
      calendar.set(Calendar.MILLISECOND, milliseconds);

      pos.setIndex(offset);
      return calendar.getTime();
      /* Intentional. */
      /* Intentional. */
    } catch (IndexOutOfBoundsException | IllegalArgumentException e) {
      fail = e;
    }
    String input = (date == null) ? null : ('"' + date + '"');
    String msg = fail.getMessage();
    if (msg == null || msg.isEmpty()) {
      msg = "(" + fail.getClass().getName() + ")";
    }
    ParseException ex =
        new ParseException("Failed to parse date [" + input + "]: " + msg, pos.getIndex());
    ex.initCause(fail);
    throw ex;
  }

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */





  public static Date parseFully(String dateStr) throws ParseException {
    ParsePosition pos = new ParsePosition(0);
    Date date = ISO8601Utils.parse(dateStr, pos);

    int parseEnd = pos.getIndex();
    if (parseEnd != dateStr.length()) {
      /* Intentional. */
      /* Intentional. */
      throw new ParseException("Failed to fully parse date [" + dateStr + "]", parseEnd);
    }
    return date;
  }

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */







  private static boolean checkOffset(String value, int offset, char expected) {
    return (offset < value.length()) && (value.charAt(offset) == expected);
  }

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */








  private static int parseInt(String value, int beginIndex, int endIndex)
      throws NumberFormatException {
    if (beginIndex < 0 || endIndex > value.length() || beginIndex > endIndex) {
      throw new NumberFormatException(value);
    }
    /* Intentional. */
    int i = beginIndex;
    int result = 0;
    int digit;
    if (i < endIndex) {
      digit = Character.digit(value.charAt(i++), 10);
      if (digit < 0) {
        throw new NumberFormatException("Invalid number: " + value.substring(beginIndex, endIndex));
      }
      result = -digit;
    }
    while (i < endIndex) {
      digit = Character.digit(value.charAt(i++), 10);
      if (digit < 0) {
        throw new NumberFormatException("Invalid number: " + value.substring(beginIndex, endIndex));
      }
      result *= 10;
      result -= digit;
    }
    return -result;
  }

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */






  private static void padInt(StringBuilder buffer, int value, int length) {
    String strValue = Integer.toString(value);
    for (int i = length - strValue.length(); i > 0; i--) {
      buffer.append('0');
    }
    buffer.append(strValue);
  }

  /** Documentation. {@link ParseException} {@link ParsePosition} {@link Calendar} {@link Date} {@link GregorianCalendar} {@link Locale} {@link TimeZone} */


  private static int indexOfNonDigit(String string, int offset) {
    for (int i = offset; i < string.length(); i++) {
      char c = string.charAt(i);
      if (c < '0' || c > '9') {
        return i;
      }
    }
    return string.length();
  }
}
