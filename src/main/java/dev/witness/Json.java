package dev.witness;

import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Deterministic JSON writer plus a small parser for the flat JSONL agent traces.
 * Maps are written in insertion order; callers build them in a fixed order so the
 * same inputs always produce byte-identical output (NFR-2).
 */
public final class Json {
    private Json() { }

    public static String write(Object value) {
        StringBuilder sb = new StringBuilder();
        write(sb, value, 0);
        sb.append('\n');
        return sb.toString();
    }

    private static void write(StringBuilder sb, Object v, int indent) {
        if (v == null) {
            sb.append("null");
        } else if (v instanceof String s) {
            quote(sb, s);
        } else if (v instanceof Number || v instanceof Boolean) {
            sb.append(v);
        } else if (v instanceof Map<?, ?> m) {
            if (m.isEmpty()) { sb.append("{}"); return; }
            sb.append("{\n");
            int i = 0;
            for (Map.Entry<?, ?> e : m.entrySet()) {
                pad(sb, indent + 2);
                quote(sb, String.valueOf(e.getKey()));
                sb.append(": ");
                write(sb, e.getValue(), indent + 2);
                if (++i < m.size()) sb.append(',');
                sb.append('\n');
            }
            pad(sb, indent);
            sb.append('}');
        } else if (v instanceof Collection<?> c) {
            if (c.isEmpty()) { sb.append("[]"); return; }
            sb.append("[\n");
            int i = 0;
            for (Object o : c) {
                pad(sb, indent + 2);
                write(sb, o, indent + 2);
                if (++i < c.size()) sb.append(',');
                sb.append('\n');
            }
            pad(sb, indent);
            sb.append(']');
        } else {
            quote(sb, v.toString());
        }
    }

    private static void pad(StringBuilder sb, int n) {
        sb.append(" ".repeat(n));
    }

    private static void quote(StringBuilder sb, String s) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                case '\n' -> sb.append("\\n");
                case '\r' -> sb.append("\\r");
                case '\t' -> sb.append("\\t");
                default -> {
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
                }
            }
        }
        sb.append('"');
    }

    /** Parses one JSON object whose values are strings, numbers, booleans or null. */
    public static Map<String, Object> parseFlatObject(String line) {
        Map<String, Object> out = new LinkedHashMap<>();
        Parser p = new Parser(line.trim());
        p.expect('{');
        p.ws();
        if (p.peek() == '}') return out;
        while (true) {
            p.ws();
            String key = p.string();
            p.ws();
            p.expect(':');
            p.ws();
            out.put(key, p.scalar());
            p.ws();
            char c = p.next();
            if (c == '}') break;
            if (c != ',') throw new IllegalArgumentException("bad JSON near " + p.pos + ": " + line);
        }
        return out;
    }

    private static final class Parser {
        final String s;
        int pos;

        Parser(String s) { this.s = s; }

        char peek() { return s.charAt(pos); }
        char next() { return s.charAt(pos++); }
        void ws() { while (pos < s.length() && Character.isWhitespace(s.charAt(pos))) pos++; }

        void expect(char c) {
            if (next() != c) throw new IllegalArgumentException("expected '" + c + "' at " + (pos - 1));
        }

        String string() {
            expect('"');
            StringBuilder sb = new StringBuilder();
            while (true) {
                char c = next();
                if (c == '"') return sb.toString();
                if (c == '\\') {
                    char e = next();
                    switch (e) {
                        case 'n' -> sb.append('\n');
                        case 't' -> sb.append('\t');
                        case 'r' -> sb.append('\r');
                        case 'u' -> { sb.append((char) Integer.parseInt(s.substring(pos, pos + 4), 16)); pos += 4; }
                        default -> sb.append(e);
                    }
                } else {
                    sb.append(c);
                }
            }
        }

        Object scalar() {
            char c = peek();
            if (c == '"') return string();
            int start = pos;
            while (pos < s.length() && ",}".indexOf(s.charAt(pos)) < 0) pos++;
            String tok = s.substring(start, pos).trim();
            if (tok.equals("null")) return null;
            if (tok.equals("true") || tok.equals("false")) return Boolean.valueOf(tok);
            if (tok.contains(".")) return Double.valueOf(tok);
            return Long.valueOf(tok);
        }
    }

    public static <T> List<T> list(Collection<T> c) {
        return new ArrayList<>(c);
    }
}
