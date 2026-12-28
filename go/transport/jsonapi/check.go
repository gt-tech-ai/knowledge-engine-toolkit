package jsonapi

import (
	"fmt"
	"slices"
	"strconv"
	"strings"

	"google.golang.org/protobuf/reflect/protoreflect"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	codec "github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/jsonapi"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/openapi/routes"
)

// CheckRoutes reports how cfg's route table disagrees with services' descriptors: a
// missing row for a binding the generator would emit, a stale row whose role or
// resource keys differ, an extra row naming a method of one of services that the
// generator would not emit, a duplicate row, and a colliding row: another service's
// row that routes the method and path of a wanted row. It returns nil when they agree,
// else one CodeInternal error listing every problem, sorted. Call it at the
// composition root and refuse to serve on an error: a table older than the
// descriptors passes raw bodies through.
//
// Pass every service registered on the server: a row of a service not in services is
// judged only for a collision, so a service left out goes unchecked. A row is keyed by
// its RPC, upper-case method and path template. It reads every descriptor on each
// call: run it once at boot, never per request.
func CheckRoutes(cfg codec.Config, services ...protoreflect.ServiceDescriptor) error {
	want, err := routes.Of(services...)
	if err != nil {
		return apperr.Wrap(err, apperr.CodeInternal, "read the service descriptors")
	}

	have, problems := indexRows(cfg.Routes)
	compared, expected := compareRows(want, have)

	problems = append(problems, compared...)
	problems = append(
		problems,
		extraRows(cfg.Routes, expected, routedBy(want), services)...,
	)

	if len(problems) == 0 {
		return nil
	}

	slices.Sort(problems)

	return apperr.New(apperr.CodeInternal, fmt.Sprintf(
		"jsonapi: the route table disagrees with the service descriptors (%d): %s; "+
			"regenerate the route table and rebuild",
		len(problems), strings.Join(problems, "; "),
	))
}

// rowID names a route row in a problem: its RPC, upper-case method and path template.
func rowID(rpc, method, path string) string {
	return rpc + " " + requestKey(method, path)
}

// requestKey names the requests a row routes: its upper-case method and path template.
func requestKey(method, path string) string {
	return strings.ToUpper(method) + " " + path
}

// indexRows keys each row of rows by rowID, and reports a duplicate for each row whose
// key an earlier row holds.
func indexRows(
	rows []codec.RouteEntry,
) (have map[string]*codec.RouteEntry, problems []string) {
	have = make(map[string]*codec.RouteEntry, len(rows))

	for i := range rows {
		row := &rows[i]
		rowKey := rowID(row.RPC, row.Method, row.PathTemplate)

		if _, seen := have[rowKey]; seen {
			problems = append(problems, "duplicate "+rowKey)

			continue
		}

		have[rowKey] = row
	}

	return have, problems
}

// routedBy holds the requestKey of every wanted row.
func routedBy(want []routes.RouteEntry) map[string]bool {
	routed := make(map[string]bool, len(want))
	for i := range want {
		routed[requestKey(want[i].Method, want[i].PathTemplate)] = true
	}

	return routed
}

// compareRows reports each wanted row that have lacks or holds stale, and returns the
// keys of every wanted row.
func compareRows(
	want []routes.RouteEntry,
	have map[string]*codec.RouteEntry,
) (problems []string, expected map[string]bool) {
	expected = make(map[string]bool, len(want))

	for i := range want {
		wanted := &want[i]
		rowKey := rowID(wanted.RPC, wanted.Method, wanted.PathTemplate)

		expected[rowKey] = true

		got, ok := have[rowKey]
		if !ok {
			problems = append(problems, "missing "+rowKey)

			continue
		}

		if field := firstDifference(wanted, got); field != "" {
			problems = append(problems, "stale "+rowKey+": "+field)
		}
	}

	return problems, expected
}

// fieldPair is one compared field of a route row: its name and its value in the table
// and in the descriptors.
type fieldPair struct {
	// name is the RouteEntry field name.
	name string
	// table is the field's value in the table's row.
	table string
	// descriptors is the field's value in the row the descriptors imply.
	descriptors string
}

// firstDifference describes the first field in which the table's row got differs from
// the descriptors' row wanted, "" when none does.
func firstDifference(wanted *routes.RouteEntry, got *codec.RouteEntry) string {
	fields := []fieldPair{
		{name: "Role", table: string(got.Role), descriptors: string(wanted.Role)},
		{name: "ResourceType", table: got.ResourceType, descriptors: wanted.ResourceType},
		{name: "SingleKey", table: got.SingleKey, descriptors: wanted.SingleKey},
		{
			name:        "CollectionKey",
			table:       got.CollectionKey,
			descriptors: wanted.CollectionKey,
		},
		{
			name:        "PaginationKey",
			table:       got.PaginationKey,
			descriptors: wanted.PaginationKey,
		},
		{name: "BodyField", table: got.BodyField, descriptors: wanted.BodyField},
		{
			name:        "RequestEnvelope",
			table:       strconv.FormatBool(got.RequestEnvelope),
			descriptors: strconv.FormatBool(wanted.RequestEnvelope),
		},
	}

	for _, field := range fields {
		if field.table != field.descriptors {
			return fmt.Sprintf("%s is %q in the table, %q in the descriptors",
				field.name, field.table, field.descriptors)
		}
	}

	return ""
}

// extraRows reports each row of rows that expected does not hold: extra when it names
// a method of one of services, colliding when it routes a method and path routed
// holds.
func extraRows(
	rows []codec.RouteEntry,
	expected, routed map[string]bool,
	services []protoreflect.ServiceDescriptor,
) []string {
	var problems []string

	for i := range rows {
		row := &rows[i]
		rowKey := rowID(row.RPC, row.Method, row.PathTemplate)

		if expected[rowKey] {
			continue
		}

		switch {
		case servedBy(row.RPC, services):
			problems = append(problems, "extra "+rowKey)
		case routed[requestKey(row.Method, row.PathTemplate)]:
			problems = append(problems, "colliding "+rowKey)
		default:
		}
	}

	return problems
}

// servedBy reports whether rpc names a method of one of services.
func servedBy(rpc string, services []protoreflect.ServiceDescriptor) bool {
	return slices.ContainsFunc(
		services,
		func(service protoreflect.ServiceDescriptor) bool {
			return strings.HasPrefix(rpc, string(service.FullName())+".")
		},
	)
}
