/*
 * Copyright (C) 2010 Google Inc.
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

package com.google.gson.stream;

/** Documentation.  */





final class JsonScope {
  private JsonScope() {}

  /** Documentation.  */
  static final int EMPTY_ARRAY = 1;

  /** Documentation.  */
  static final int NONEMPTY_ARRAY = 2;

  /** Documentation.  */
  static final int EMPTY_OBJECT = 3;

  /** Documentation.  */
  static final int DANGLING_NAME = 4;

  /** Documentation.  */
  static final int NONEMPTY_OBJECT = 5;

  /** Documentation.  */
  static final int EMPTY_DOCUMENT = 6;

  /** Documentation.  */
  static final int NONEMPTY_DOCUMENT = 7;

  /** Documentation.  */
  static final int CLOSED = 8;
}
