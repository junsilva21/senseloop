package com.senseloop.core.integration.http;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import com.senseloop.core.integration.http.JsonReader.JsonFormatException;

import org.junit.Test;

import java.util.List;
import java.util.Map;

public class JsonReaderTest {

    @SuppressWarnings("unchecked")
    @Test public void readsObjectsArraysAndScalars() {
        Map<String, Object> m = (Map<String, Object>) JsonReader.parse(
                " {\"a\": 1, \"b\": -2.5, \"c\": [true, false, null], \"d\": {\"e\": \"x\"}, \"f\": 1e3} ");
        assertEquals(Long.valueOf(1), m.get("a"));
        assertEquals(Double.valueOf(-2.5), m.get("b"));
        List<Object> c = (List<Object>) m.get("c");
        assertEquals(Boolean.TRUE, c.get(0));
        assertEquals(Boolean.FALSE, c.get(1));
        assertNull(c.get(2));
        assertEquals("x", ((Map<String, Object>) m.get("d")).get("e"));
        assertEquals(Double.valueOf(1000.0), m.get("f"));
    }

    @Test public void readsEscapesAndUnicode() {
        // \u00e9 = é, \ud83d\ude00 = 😀 (서로게이트 쌍)
        Object v = JsonReader.parse("\"q\\\"\\\\\\/\\b\\f\\n\\r\\t \\u00e9 \\ud83d\\ude00 한글\"");
        assertEquals("q\"\\/\b\f\n\r\t é 😀 한글", v);
    }

    @Test public void emptyContainers() {
        assertTrue(((Map<?, ?>) JsonReader.parse("{}")).isEmpty());
        assertTrue(((List<?>) JsonReader.parse("[ ]")).isEmpty());
    }

    @Test public void hugeIntegerFallsBackToDouble() {
        assertTrue(JsonReader.parse("99999999999999999999") instanceof Double);
    }

    @Test public void lastDuplicateKeyWins() {
        Map<?, ?> m = (Map<?, ?>) JsonReader.parse("{\"a\":1,\"a\":2}");
        assertEquals(Long.valueOf(2), m.get("a"));
    }

    @Test public void rejectsMalformedDocuments() {
        String[] bad = {
                "", "   ", "{", "[1,", "{\"a\"}", "{\"a\":}", "{a:1}", "{\"a\":1,}", "[1 2]", "\"abc", "\"a\\x\"",
                "\"\\u12\"", "\"\\uzzzz\"", "nul", "tru", "-", "1.", "1e", "01x", "{} x", "[]]", "\"a\nb\""
        };
        for (String s : bad) {
            try {
                JsonReader.parse(s);
                fail("읽혀서는 안 된다: " + s);
            } catch (JsonFormatException expected) {
                // 기대한 오류
            }
        }
    }

    @Test public void rejectsNull() {
        try {
            JsonReader.parse(null);
            fail();
        } catch (JsonFormatException expected) {
            // 기대한 오류
        }
    }

    @Test public void rejectsTooDeepNesting() {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 200; i++) sb.append('[');
        for (int i = 0; i < 200; i++) sb.append(']');
        try {
            JsonReader.parse(sb.toString());
            fail();
        } catch (JsonFormatException expected) {
            // StackOverflowError가 아니라 JsonFormatException이어야 한다
        }
    }

    @Test public void acceptsNestingWithinLimit() {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 60; i++) sb.append('[');
        for (int i = 0; i < 60; i++) sb.append(']');
        JsonReader.parse(sb.toString());
    }
}
