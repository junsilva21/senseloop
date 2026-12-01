package com.senseloop.core.session.api;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.fail;

/** SubmissionJson의 수·문자열 표기 규칙. */
public class SubmissionJsonTest {

    @Test
    public void doubles_integralWithoutFraction_otherwiseJavaFormat() {
        assertEquals("35", SubmissionJson.formatDouble(35.0));
        assertEquals("0", SubmissionJson.formatDouble(0.0));
        assertEquals("19.25", SubmissionJson.formatDouble(19.25));
        assertEquals("-3", SubmissionJson.formatDouble(-3.0));
        assertEquals("1.0E15", SubmissionJson.formatDouble(1e15)); // 정수 표기 범위 밖은 Java 형식(JSON 지수 표기로 유효)
    }

    @Test
    public void doubles_nanAndInfinityRejected() {
        for (double bad : new double[]{Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY}) {
            try {
                SubmissionJson.formatDouble(bad);
                fail("JSON에 쓸 수 없는 수: " + bad);
            } catch (IllegalArgumentException expected) {
                // ok
            }
        }
    }

    @Test
    public void strings_escapeQuotesBackslashAndControls_keepUnicode() {
        StringBuilder sb = new StringBuilder();
        SubmissionJson.quote(sb, "a\"b\\c\nd\te\u0001센서");
        assertEquals("\"a\\\"b\\\\c\\nd\\te\\u0001센서\"", sb.toString());
    }
}
