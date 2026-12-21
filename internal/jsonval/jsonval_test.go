package jsonval

import (
	"encoding/json"
	"math"
	"testing"
)

func TestIntegerRulesStaySeparate(t *testing.T) {
	cases := []struct {
		name  string
		value any
		int   bool
		exact bool
		count bool
	}{
		{"integer", json.Number("3"), true, true, true},
		{"zero", json.Number("0"), true, true, true},
		{"negative", json.Number("-2"), true, true, false},
		{"whole float spelling", json.Number("3.0"), true, false, false},
		{"fraction", json.Number("1.5"), false, false, false},
		{"bool", true, false, false, false},
		{"string", "3", false, false, false},
		{"missing", nil, false, false, false},
		{"go float", 3.0, true, true, false},
		{"huge", json.Number("1e30"), false, false, false},
		{"nan", math.NaN(), false, false, false},
		{"inf", math.Inf(1), false, false, false},
	}
	for _, c := range cases {
		if _, ok := Int(c.value); ok != c.int {
			t.Errorf("%s: Int ok = %v, want %v", c.name, ok, c.int)
		}
		if _, ok := ExactInt(c.value); ok != c.exact {
			t.Errorf("%s: ExactInt ok = %v, want %v", c.name, ok, c.exact)
		}
		if (Count(c.value) != nil) != c.count {
			t.Errorf("%s: Count present = %v, want %v", c.name, Count(c.value) != nil, c.count)
		}
	}
	if got := Count(json.Number("0")); got == nil || *got != 0 {
		t.Errorf("a recorded zero must stay zero, got %v", got)
	}
}

func TestNumberRefusesBoolAndString(t *testing.T) {
	for _, v := range []any{true, "1", nil, []any{1}} {
		if _, ok := Number(v); ok {
			t.Errorf("%#v shouldn't read as a number", v)
		}
	}
	if f, ok := Number(json.Number("2.50")); !ok || f != 2.5 {
		t.Errorf("Number(2.50) = %v, %v", f, ok)
	}
}

func TestDecodeKeepsNumberSpelling(t *testing.T) {
	var m map[string]any
	if err := Decode([]byte(`{"a": 4.0, "b": 4}`), &m); err != nil {
		t.Fatal(err)
	}
	if m["a"] != json.Number("4.0") || m["b"] != json.Number("4") {
		t.Fatalf("spelling lost: %#v", m)
	}
	body, err := Marshal(m)
	if err != nil || string(body) != `{"a":4.0,"b":4}` {
		t.Fatalf("Marshal = %s, %v", body, err)
	}
}

func TestMarshalDoesNotEscapeHTML(t *testing.T) {
	body, err := MarshalIndent(map[string]any{"x": "<a>&"})
	if err != nil || string(body) != "{\n  \"x\": \"<a>&\"\n}\n" {
		t.Fatalf("MarshalIndent = %q, %v", body, err)
	}
}

func TestTruthyMirrorsPython(t *testing.T) {
	falsy := []any{nil, false, "", []any{}, map[string]any{}, json.Number("0"), 0, 0.0}
	for _, v := range falsy {
		if Truthy(v) {
			t.Errorf("%#v should be falsy", v)
		}
	}
	truthy := []any{true, "x", []any{nil}, map[string]any{"a": nil}, json.Number("0.5"), -1}
	for _, v := range truthy {
		if !Truthy(v) {
			t.Errorf("%#v should be truthy", v)
		}
	}
}
