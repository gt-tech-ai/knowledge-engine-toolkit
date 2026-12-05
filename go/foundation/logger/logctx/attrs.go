package logctx

import (
	"context"
	"log/slog"
	"slices"
)

// MaxAttrs is the most attributes one context carries through WithAttrs, so a
// binding in a loop cannot grow every log line without bound.
const MaxAttrs = 16

// attrsKey is the context key under which WithAttrs stores its attributes.
const attrsKey contextKey = "log_attrs"

// WithAttrs returns a child of ctx carrying args, given as slog.Logger.With takes them
// (alternating key/value pairs or slog.Attr values), on top of the attributes ctx
// already carries. Every record logged with the child — through Logger.WithContext or
// a handler built here receiving it — carries them, beside the correlation, trace and
// span ids. ctx itself is unchanged.
//
// Keys are a fixed vocabulary chosen by the code (an entity's id field), never derived
// from data: rebinding a key replaces its value in place, keeping the order keys were
// first bound in, and a new key past MaxAttrs is dropped. Values are ids and small
// scalars, not payloads.
func WithAttrs(ctx context.Context, args ...any) context.Context {
	added := slog.Group("", args...).Value.Group()
	if len(added) == 0 {
		return ctx
	}

	attrs := slices.Clone(Attrs(ctx))

	for _, attr := range added {
		index := slices.IndexFunc(attrs, func(have slog.Attr) bool {
			return have.Key == attr.Key
		})

		if index >= 0 {
			attrs[index] = attr

			continue
		}

		if len(attrs) < MaxAttrs {
			attrs = append(attrs, attr)
		}
	}

	return context.WithValue(ctx, attrsKey, attrs)
}

// Attrs returns the attributes WithAttrs bound to ctx, in the order their keys were
// first bound, or nil when it carries none. The slice is shared: do not modify it.
func Attrs(ctx context.Context) []slog.Attr {
	if attrs, ok := ctx.Value(attrsKey).([]slog.Attr); ok {
		return attrs
	}

	return nil
}

// AttrArgs returns Attrs(ctx) as arguments for slog.Logger.With (each a slog.Attr),
// or nil when ctx carries none.
func AttrArgs(ctx context.Context) []any {
	attrs := Attrs(ctx)
	if len(attrs) == 0 {
		return nil
	}

	args := make([]any, len(attrs))
	for i, attr := range attrs {
		args[i] = attr
	}

	return args
}
