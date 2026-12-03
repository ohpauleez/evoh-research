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

import com.google.gson.internal.ReflectionAccessFilterHelper;
import java.lang.reflect.AccessibleObject;

/** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */






















public interface ReflectionAccessFilter {
  /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */




  enum FilterResult {
    /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */





    ALLOW,
    /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */




    INDECISIVE,
    /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */


















    BLOCK_INACCESSIBLE,
    /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */



    BLOCK_ALL
  }

  /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */



















  ReflectionAccessFilter BLOCK_INACCESSIBLE_JAVA =
      new ReflectionAccessFilter() {
        @Override
        public FilterResult check(Class<?> rawClass) {
          return ReflectionAccessFilterHelper.isJavaType(rawClass)
              ? FilterResult.BLOCK_INACCESSIBLE
              : FilterResult.INDECISIVE;
        }

        @Override
        public String toString() {
          return "ReflectionAccessFilter#BLOCK_INACCESSIBLE_JAVA";
        }
      };

  /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */















  ReflectionAccessFilter BLOCK_ALL_JAVA =
      new ReflectionAccessFilter() {
        @Override
        public FilterResult check(Class<?> rawClass) {
          return ReflectionAccessFilterHelper.isJavaType(rawClass)
              ? FilterResult.BLOCK_ALL
              : FilterResult.INDECISIVE;
        }

        @Override
        public String toString() {
          return "ReflectionAccessFilter#BLOCK_ALL_JAVA";
        }
      };

  /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */















  ReflectionAccessFilter BLOCK_ALL_ANDROID =
      new ReflectionAccessFilter() {
        @Override
        public FilterResult check(Class<?> rawClass) {
          return ReflectionAccessFilterHelper.isAndroidType(rawClass)
              ? FilterResult.BLOCK_ALL
              : FilterResult.INDECISIVE;
        }

        @Override
        public String toString() {
          return "ReflectionAccessFilter#BLOCK_ALL_ANDROID";
        }
      };

  /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */
















  ReflectionAccessFilter BLOCK_ALL_PLATFORM =
      new ReflectionAccessFilter() {
        @Override
        public FilterResult check(Class<?> rawClass) {
          return ReflectionAccessFilterHelper.isAnyPlatformType(rawClass)
              ? FilterResult.BLOCK_ALL
              : FilterResult.INDECISIVE;
        }

        @Override
        public String toString() {
          return "ReflectionAccessFilter#BLOCK_ALL_PLATFORM";
        }
      };

  /** Documentation. {@link ReflectionAccessFilterHelper} {@link AccessibleObject} */





  FilterResult check(Class<?> rawClass);
}
