/*
 * Copyright (C) 2022 Google Inc.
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

package com.google.gson;

import com.google.gson.stream.JsonWriter;
import java.util.Objects;

/** Documentation. {@link JsonWriter} {@link Objects} */
















public final class FormattingStyle {
  private final String newline;
  private final String indent;
  private final boolean spaceAfterSeparators;

  /** Documentation. {@link JsonWriter} {@link Objects} */








  public static final FormattingStyle COMPACT = new FormattingStyle("", "", false);

  /** Documentation. {@link JsonWriter} {@link Objects} */








  public static final FormattingStyle PRETTY = new FormattingStyle("\n", "  ", true);

  private FormattingStyle(String newline, String indent, boolean spaceAfterSeparators) {
    Objects.requireNonNull(newline, "newline == null");
    Objects.requireNonNull(indent, "indent == null");
    if (!newline.matches("[\r\n]*")) {
      throw new IllegalArgumentException(
          "Only combinations of \\n and \\r are allowed in newline.");
    }
    if (!indent.matches("[ \t]*")) {
      throw new IllegalArgumentException(
          "Only combinations of spaces and tabs are allowed in indent.");
    }
    this.newline = newline;
    this.indent = indent;
    this.spaceAfterSeparators = spaceAfterSeparators;
  }

  /** Documentation. {@link JsonWriter} {@link Objects} */












  public FormattingStyle withNewline(String newline) {
    return new FormattingStyle(newline, this.indent, this.spaceAfterSeparators);
  }

  /** Documentation. {@link JsonWriter} {@link Objects} */








  public FormattingStyle withIndent(String indent) {
    return new FormattingStyle(this.newline, indent, this.spaceAfterSeparators);
  }

  /** Documentation. {@link JsonWriter} {@link Objects} */











  public FormattingStyle withSpaceAfterSeparators(boolean spaceAfterSeparators) {
    return new FormattingStyle(this.newline, this.indent, spaceAfterSeparators);
  }

  /** Documentation. {@link JsonWriter} {@link Objects} */





  public String getNewline() {
    return this.newline;
  }

  /** Documentation. {@link JsonWriter} {@link Objects} */





  public String getIndent() {
    return this.indent;
  }

  /** Documentation. {@link JsonWriter} {@link Objects} */




  public boolean usesSpaceAfterSeparators() {
    return this.spaceAfterSeparators;
  }
}
