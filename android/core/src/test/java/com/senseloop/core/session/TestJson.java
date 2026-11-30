package com.senseloop.core.session;

import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 테스트 전용 작은 JSON 파서. API 문서의 예시 JSON과 Core가 만든 JSON을 "의미가 같은가"로 비교하려고 쓴다.
 * 객체는 Map(키 순서 무시하고 비교됨), 배열은 List, 수는 BigDecimal(끝 0 제거), 나머지는 String·Boolean·null이다.
 * 그래서 35와 35.0은 같은 값으로 본다.
 */
final class TestJson {
    private final String s;
    private int pos;

    private TestJson(String s) {
        this.s = s;
    }

    static Object parse(String json) {
        TestJson p = new TestJson(json);
        Object v = p.value();
        p.ws();
        if (p.pos != json.length()) throw new IllegalArgumentException("JSON 뒤에 남은 문자: " + p.pos);
        return v;
    }

    private void ws() {
        while (pos < s.length() && Character.isWhitespace(s.charAt(pos))) pos++;
    }

    private Object value() {
        ws();
        char c = s.charAt(pos);
        if (c == '{') return object();
        if (c == '[') return array();
        if (c == '"') return string();
        if (s.startsWith("true", pos)) { pos += 4; return Boolean.TRUE; }
        if (s.startsWith("false", pos)) { pos += 5; return Boolean.FALSE; }
        if (s.startsWith("null", pos)) { pos += 4; return null; }
        return number();
    }

    private Map<String, Object> object() {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        pos++; // {
        ws();
        if (s.charAt(pos) == '}') { pos++; return m; }
        while (true) {
            ws();
            String k = string();
            ws();
            expect(':');
            if (m.containsKey(k)) throw new IllegalArgumentException("키 중복: " + k);
            m.put(k, value());
            ws();
            if (s.charAt(pos) == ',') { pos++; continue; }
            expect('}');
            return m;
        }
    }

    private List<Object> array() {
        List<Object> a = new ArrayList<Object>();
        pos++; // [
        ws();
        if (s.charAt(pos) == ']') { pos++; return a; }
        while (true) {
            a.add(value());
            ws();
            if (s.charAt(pos) == ',') { pos++; continue; }
            expect(']');
            return a;
        }
    }

    private String string() {
        expect('"');
        StringBuilder sb = new StringBuilder();
        while (true) {
            char c = s.charAt(pos++);
            if (c == '"') return sb.toString();
            if (c < 0x20) throw new IllegalArgumentException("문자열 안의 제어 문자");
            if (c != '\\') { sb.append(c); continue; }
            char e = s.charAt(pos++);
            switch (e) {
                case '"': sb.append('"'); break;
                case '\\': sb.append('\\'); break;
                case '/': sb.append('/'); break;
                case 'n': sb.append('\n'); break;
                case 'r': sb.append('\r'); break;
                case 't': sb.append('\t'); break;
                case 'b': sb.append('\b'); break;
                case 'f': sb.append('\f'); break;
                case 'u':
                    sb.append((char) Integer.parseInt(s.substring(pos, pos + 4), 16));
                    pos += 4;
                    break;
                default: throw new IllegalArgumentException("잘못된 이스케이프: " + e);
            }
        }
    }

    private BigDecimal number() {
        int start = pos;
        while (pos < s.length() && "+-0123456789.eE".indexOf(s.charAt(pos)) >= 0) pos++;
        if (start == pos) throw new IllegalArgumentException("값이 아님: " + pos);
        BigDecimal d = new BigDecimal(s.substring(start, pos)).stripTrailingZeros();
        return d.signum() == 0 ? BigDecimal.ZERO : d;
    }

    private void expect(char c) {
        if (s.charAt(pos) != c) throw new IllegalArgumentException("'" + c + "' 필요, 위치 " + pos);
        pos++;
    }
}
