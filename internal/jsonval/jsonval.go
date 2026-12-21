// Package jsonval reads generic decoded JSON without inventing
// values. Numbers arrive as json.Number, so their original
// spelling survives until a computation needs them, and a bool
// is never a number here, matching Python's checks.
//
// The three integer rules are deliberately separate. Log calls
// accept a whole float, suite settings refuse a float spelling,
// and Codex counts also refuse negatives.
package jsonval

import (
	"bytes"
	"encoding/json"
)

// Decode decodes data with UseNumber.
func Decode(data []byte, v any) error {
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	return dec.Decode(v)
}

func encode(value any, indent bool) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if indent {
		enc.SetIndent("", "  ")
	}
	if err := enc.Encode(value); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

// Marshal encodes value without HTML escaping and without a
// trailing newline.
func Marshal(value any) ([]byte, error) {
	body, err := encode(value, false)
	if err != nil {
		return nil, err
	}
	return bytes.TrimRight(body, "\n"), nil
}

// MarshalIndent encodes value without HTML escaping, indented
// by two spaces and ending in a newline, like Python's files.
func MarshalIndent(value any) ([]byte, error) {
	return encode(value, true)
}

// Map returns v as a JSON object.
func Map(v any) (map[string]any, bool) {
	m, ok := v.(map[string]any)
	return m, ok
}

// Number returns v as a float. Bools and strings aren't numbers.
func Number(v any) (float64, bool) {
	switch n := v.(type) {
	case json.Number:
		f, err := n.Float64()
		return f, err == nil
	case float64:
		return n, true
	case int:
		return float64(n), true
	case int64:
		return float64(n), true
	}
	return 0, false
}

// Int accepts an integer or a whole float that fits in an int64.
// A value too large to represent exactly stays missing rather
// than clamping to a number the log never recorded.
func Int(v any) (int64, bool) {
	switch n := v.(type) {
	case json.Number:
		if i, err := n.Int64(); err == nil {
			return i, true
		}
		if f, err := n.Float64(); err == nil && f == float64(int64(f)) {
			return int64(f), true
		}
	case float64:
		if i := int64(n); float64(i) == n {
			return i, true
		}
	case int:
		return int64(n), true
	case int64:
		return n, true
	}
	return 0, false
}

// ExactInt accepts only an integer spelling from decoded JSON.
// A Go float still passes when it's whole, because suite
// settings reach it both ways.
func ExactInt(v any) (int64, bool) {
	switch n := v.(type) {
	case json.Number:
		i, err := n.Int64()
		return i, err == nil
	case float64:
		if n == float64(int64(n)) {
			return int64(n), true
		}
	}
	return 0, false
}

// Count accepts only a non-negative JSON integer, matching
// Python's type(value) is int check. A float spelling, a bool,
// a string, and a missing value all stay nil.
func Count(v any) *int64 {
	n, isNumber := v.(json.Number)
	if !isNumber {
		if i, isInt := v.(int64); isInt && i >= 0 {
			return &i
		}
		if i, isInt := v.(int); isInt && i >= 0 {
			v64 := int64(i)
			return &v64
		}
		return nil
	}
	i, err := n.Int64()
	if err != nil || i < 0 {
		return nil
	}
	return &i
}

// NumberPtr returns Number as a pointer, or nil.
func NumberPtr(v any) *float64 {
	if f, ok := Number(v); ok {
		return &f
	}
	return nil
}

// IntPtr returns Int as a pointer, or nil.
func IntPtr(v any) *int64 {
	if i, ok := Int(v); ok {
		return &i
	}
	return nil
}

// StringPtr returns v as a string pointer, or nil.
func StringPtr(v any) *string {
	if s, ok := v.(string); ok {
		return &s
	}
	return nil
}

// Truthy mirrors Python truthiness for decoded JSON values.
func Truthy(v any) bool {
	switch n := v.(type) {
	case nil:
		return false
	case bool:
		return n
	case string:
		return n != ""
	case []any:
		return len(n) > 0
	case map[string]any:
		return len(n) > 0
	default:
		if f, ok := Number(v); ok {
			return f != 0
		}
		return true
	}
}
