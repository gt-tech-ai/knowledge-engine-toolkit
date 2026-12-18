package docstore

import (
	"context"
	"encoding/json"

	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/structpb"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/types"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/foundation/chartspec"
)

const (
	// chartSpecKindName is the registry name of the ChartSpec kind.
	chartSpecKindName = "chartspec"

	// chartSpecDomain is foundation/chartspec's node hash domain, so a document keeps
	// the addresses it already has.
	chartSpecDomain types.Domain = "chartspec/v1"
)

// ChartSpecKind returns the kind for ChartSpec documents. A document is a
// structpb.Struct holding the ChartSpec wire form (ChartSpec is not a protobuf message);
// the kind encodes it with chartspec.Encode and decodes it with chartspec.Decode, so
// every node keeps the hash, body and domain foundation/chartspec gave it. A document
// that is not a Struct, or whose content is not a ChartSpec, is CodeInvalidInput.
func ChartSpecKind() Kind {
	return Kind{
		Encode: encodeChartSpec, Decode: decodeChartSpec, Validate: checkChartSpec,
		Name: chartSpecKindName, Domain: chartSpecDomain, Refs: nil,
		ValidateSave: nil, RollbackRefs: nil,
	}
}

// structOf returns msg as a Struct; anything else is CodeInvalidInput.
func structOf(msg proto.Message) (*structpb.Struct, error) {
	doc, ok := msg.(*structpb.Struct)
	if !ok || doc == nil {
		return nil, apperr.New(apperr.CodeInvalidInput,
			"docstore: a chartspec document is a google.protobuf.Struct")
	}

	return doc, nil
}

// checkChartSpec refuses a document that is not a Struct.
func checkChartSpec(msg proto.Message) error {
	_, err := structOf(msg)

	return err
}

// encodeChartSpec encodes the ChartSpec a Struct holds.
func encodeChartSpec(msg proto.Message) (Tree, error) {
	doc, err := structOf(msg)
	if err != nil {
		return Tree{}, err
	}

	wire, err := doc.MarshalJSON()
	if err != nil {
		return Tree{}, apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: encode chartspec document")
	}

	var spec types.ChartSpec

	err = json.Unmarshal(wire, &spec)
	if err != nil {
		return Tree{}, apperr.Wrap(err, apperr.CodeInvalidInput,
			"docstore: the document is not a ChartSpec")
	}

	tree, err := chartspec.Encode(&spec)
	if err != nil {
		return Tree{}, err
	}

	bodies := make(map[types.Hash][]byte, len(tree.Nodes))

	for hash, current := range tree.Nodes {
		bodies[types.Hash(hash)], err = current.Canonical()
		if err != nil {
			return Tree{}, err
		}
	}

	return Tree{Bodies: bodies, Root: types.Hash(tree.Root)}, nil
}

// decodeChartSpec rebuilds the spec at root and returns its wire form as a Struct.
func decodeChartSpec(
	ctx context.Context,
	root types.Hash,
	get Getter,
) (proto.Message, error) {
	read := newReader(get, chartSpecDomain)

	err := read.loadTree(ctx, root)
	if err != nil {
		return nil, err
	}

	nodes := make(map[chartspec.Hash]chartspec.Node, len(read.bodies))

	for hash, body := range read.bodies {
		var current chartspec.Node

		err = json.Unmarshal(body, &current)
		if err != nil {
			return nil, apperr.Wrap(err, apperr.CodeInvalidInput,
				"docstore: invalid chartspec node "+hash.String())
		}

		nodes[chartspec.Hash(hash)] = current
	}

	spec, err := chartspec.Decode(chartspec.Hash(root),
		func(hash chartspec.Hash) (chartspec.Node, bool) {
			current, ok := nodes[hash]

			return current, ok
		})
	if err != nil {
		return nil, err
	}

	wire, err := spec.Wire()
	if err != nil {
		return nil, err
	}

	out := new(structpb.Struct)

	err = out.UnmarshalJSON(wire)
	if err != nil {
		return nil, apperr.Wrap(err, apperr.CodeInternal,
			"docstore: render chartspec document")
	}

	return out, nil
}
