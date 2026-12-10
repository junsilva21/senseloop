package com.senseloop.core.integration.http;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 서버 응답 JSON을 읽는 작은 파서.
 *
 * 무엇인지: JSON 문자열을 Map·List·String·Long·Double·Boolean·null로 바꾼다.
 *   객체는 Map<String, Object>, 배열은 List<Object>가 된다. 소수점이나 지수가 없는 수는 Long, 나머지 수는 Double이다.
 * 왜 필요한지: Core 모듈은 Gson 같은 외부 라이브러리를 쓰지 않는 규칙이다(SubmissionJson 머리말). 그래서 응답을 읽는 코드도 직접 둔다.
 *   읽기만 한다. 서버에 보내는 JSON은 ApiJson이 문자열로 직접 만든다.
 * 어떻게 동작하는지: 잘못된 JSON이면 JsonFormatException을 던진다. 호출한 쪽은 이것을 "응답을 읽을 수 없음"으로 처리한다.
 *   객체에 같은 키가 두 번 있으면 뒤의 값을 쓴다. 중첩이 64단계를 넘으면 오류로 본다(깊은 중첩으로 스택이 넘치는 것을 막는다).
 */
public final class JsonReader {

    /** 읽을 수 없는 JSON. */
    public static final class JsonFormatException extends RuntimeException {
        public JsonFormatException(String message) {
            super(message);
        }
    }

    private static final int MAX_DEPTH = 64;

    private final String s;
    private int pos;

    private JsonReader(String s) {
        this.s = s;
    }

    /** JSON 문서 하나를 읽는다. 문서 뒤에 공백이 아닌 글자가 남아 있으면 오류다. */
    public static Object parse(String json) {
        if (json == null) throw new JsonFormatException("JSON이 null이다");
        JsonReader r = new JsonReader(json);
        Object v = r.value(0);
        r.ws();
        if (r.pos != json.length()) throw new JsonFormatException("JSON 뒤에 남은 글자: " + r.pos);
        return v;
    }

    private void ws() {
        while (pos < s.length()) {
            char c = s.charAt(pos);
            if (c == ' ' || c == '\t' || c == '\n' || c == '\r') pos++;
            else break;
        }
    }

    private char peek() {
        if (pos >= s.length()) throw new JsonFormatException("JSON이 중간에 끝났다");
        return s.charAt(pos);
    }

    private void expect(char c) {
        if (peek() != c) throw new JsonFormatException("'" + c + "'가 필요하다: " + pos);
        pos++;
    }

    private Object value(int depth) {
        if (depth > MAX_DEPTH) throw new JsonFormatException("중첩이 너무 깊다");
        ws();
        char c = peek();
        if (c == '{') return object(depth);
        if (c == '[') return array(depth);
        if (c == '"') return string();
        if (s.startsWith("true", pos)) { pos += 4; return Boolean.TRUE; }
        if (s.startsWith("false", pos)) { pos += 5; return Boolean.FALSE; }
        if (s.startsWith("null", pos)) { pos += 4; return null; }
        return number();
    }

    private Map<String, Object> object(int depth) {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        pos++; // {
        ws();
        if (peek() == '}') { pos++; return m; }
        while (true) {
            ws();
            if (peek() != '"') throw new JsonFormatException("키는 문자열이어야 한다: " + pos);
            String key = string();
            ws();
            expect(':');
            m.put(key, value(depth + 1));
            ws();
            char c = peek();
            if (c == ',') { pos++; continue; }
            expect('}');
            return m;
        }
    }

    private List<Object> array(int depth) {
        List<Object> list = new ArrayList<Object>();
        pos++; // [
        ws();
        if (peek() == ']') { pos++; return list; }
        while (true) {
            list.add(value(depth + 1));
            ws();
            char c = peek();
            if (c == ',') { pos++; continue; }
            expect(']');
            return list;
        }
    }

    private String string() {
        expect('"');
        StringBuilder sb = new StringBuilder();
        while (true) {
            char c = peek();
            pos++;
            if (c == '"') return sb.toString();
            if (c < 0x20) throw new JsonFormatException("문자열 안에 제어 문자가 있다: " + (pos - 1));
            if (c != '\\') { sb.append(c); continue; }
            char e = peek();
            pos++;
            switch (e) {
                case '"': sb.append('"'); break;
                case '\\': sb.append('\\'); break;
                case '/': sb.append('/'); break;
                case 'b': sb.append('\b'); break;
                case 'f': sb.append('\f'); break;
                case 'n': sb.append('\n'); break;
                case 'r': sb.append('\r'); break;
                case 't': sb.append('\t'); break;
                case 'u':
                    if (pos + 4 > s.length()) throw new JsonFormatException("\\u 뒤에 16진수 4자리가 필요하다");
                    int code = 0;
                    for (int i = 0; i < 4; i++) {
                        int d = Character.digit(s.charAt(pos + i), 16);
                        if (d < 0) throw new JsonFormatException("\\u 뒤가 16진수가 아니다: " + (pos + i));
                        code = code * 16 + d;
                    }
                    pos += 4;
                    sb.append((char) code);
                    break;
                default:
                    throw new JsonFormatException("알 수 없는 이스케이프: \\" + e);
            }
        }
    }

    private Object number() {
        int start = pos;
        if (peek() == '-') pos++;
        int digitsStart = pos;
        while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
        if (pos == digitsStart) throw new JsonFormatException("값을 읽을 수 없다: " + start);
        boolean integral = true;
        if (pos < s.length() && s.charAt(pos) == '.') {
            integral = false;
            pos++;
            int fracStart = pos;
            while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
            if (pos == fracStart) throw new JsonFormatException("소수점 뒤에 숫자가 필요하다: " + start);
        }
        if (pos < s.length() && (s.charAt(pos) == 'e' || s.charAt(pos) == 'E')) {
            integral = false;
            pos++;
            if (pos < s.length() && (s.charAt(pos) == '+' || s.charAt(pos) == '-')) pos++;
            int expStart = pos;
            while (pos < s.length() && Character.isDigit(s.charAt(pos))) pos++;
            if (pos == expStart) throw new JsonFormatException("지수 뒤에 숫자가 필요하다: " + start);
        }
        String text = s.substring(start, pos);
        if (integral) {
            try {
                return Long.valueOf(text);
            } catch (NumberFormatException overflow) {
                return Double.valueOf(text);
            }
        }
        return Double.valueOf(text);
    }
}
