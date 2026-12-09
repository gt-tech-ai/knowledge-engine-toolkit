package unit_test

import (
	"context"
	"testing"

	"github.com/stretchr/testify/require"
	"go.uber.org/mock/gomock"

	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/clients/connector/s3inventory"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/apperr"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/core/interfaces"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/fixtures"
	"github.com/gt-tech-ai/knowledge-engine-toolkit/go/tests/mocks"
)

// inventoryPrefix is the fixture report's configuration folder
// (destination-prefix/source-bucket/config-ID/).
const inventoryPrefix = "inv/b/cfg/"

// prefixCfg is inventoryCfg naming the report's folder instead of one manifest.
func prefixCfg() interfaces.SourceConfig {
	return inventoryCfgWith(func(scope *s3inventory.Scope) {
		scope.InventoryManifestKey = ""
		scope.InventoryPrefix = inventoryPrefix
	})
}

// reportKeys lists the report folder as S3 Inventory leaves it, over two listing pages:
// a complete report of 11-04, the complete report of 11-05 (the fixture's manifest), a
// report of 11-06 whose checksum is not written yet, data files and a Hive symlink.
func reportKeys(storageClient *mocks.MockStorageClient) {
	obj := func(key string) interfaces.StorageObject {
		return fixtures.Build(func(row *interfaces.StorageObject) {
			row.Key = inventoryPrefix + key
		})
	}
	storageClient.EXPECT().
		ListObjectsPageToken(gomock.Any(), textReports, inventoryPrefix, "", gomock.Any()).
		Return([]interfaces.StorageObject{
			obj("2026-11-04T00-00Z/manifest.checksum"),
			obj("2026-11-04T00-00Z/manifest.json"),
			obj("2026-11-05T00-00Z/manifest.json"),
			obj("data/1.csv.gz"),
		}, "page2", nil)
	storageClient.EXPECT().
		ListObjectsPageToken(gomock.Any(), textReports, inventoryPrefix, "page2", gomock.Any()).
		Return([]interfaces.StorageObject{
			obj("2026-11-05T00-00Z/manifest.checksum"),
			obj("2026-11-06T00-00Z/manifest.json"),
			obj("hive/dt=2026-11-06-00-00/symlink.txt"),
		}, "", nil)
}

// TestS3Inventory_ReadsTheNewestCompleteReportUnderAPrefix tests the inventory source
// configured with the report's folder rather than one manifest key.
//
// Why this test is important:
//   - S3 Inventory writes a new dated report each day, so a connector that stored one
//     manifest key would read a stale report from the second day on. A report whose
//     manifest.checksum is not written yet is still being delivered and must not be read.
//   - A sync that crashes and resumes after the next report lands must finish the report
//     it started: the token's file and row indexes mean nothing in another report.
//
// What it tests:
//   - with no manifest key, the source reads the newest report that has a checksum
//     (11-05, not the incomplete 11-06), and drains to the same objects as the fixture
//   - its tokens name that report ("2026-11-05T00-00Z/1:1" after three objects), and a
//     fresh source resumed from one reads that report without listing the folder
//   - a folder with no complete report is CodeNotFound; a config with neither a manifest
//     key nor a folder is CodeInvalidInput at build
func TestS3Inventory_ReadsTheNewestCompleteReportUnderAPrefix(t *testing.T) {
	t.Parallel()

	ctx := context.Background()
	fixture := newInventoryFixture(t, textCsv)
	source := func(list func(*mocks.MockStorageClient)) *s3inventory.Source {
		storageClient := mocks.NewMockStorageClient(gomock.NewController(t))
		fixture.serve(storageClient, map[string]int{})
		list(storageClient)

		src, err := newInventorySource(
			ctx,
			new(prefixCfg()),
			stubBuilder(storageClient, nil),
		)
		require.NoError(t, err)

		return src
	}

	_, afterThree, err := source(reportKeys).ListPage(ctx, "", listPageInputAPrefix)
	require.NoError(t, err)

	all := drain(t, source(reportKeys), "", drainInput)
	rest := drain(
		t,
		source(func(*mocks.MockStorageClient) {}),
		afterThree,
		drainInputAPrefix,
	)
	_, _, emptyErr := source(func(sc *mocks.MockStorageClient) {
		sc.EXPECT().
			ListObjectsPageToken(gomock.Any(), textReports, inventoryPrefix, "", gomock.Any()).
			Return([]interfaces.StorageObject{
				fixtures.Build(func(row *interfaces.StorageObject) {
					row.Key = inventoryPrefix + "2026-11-06T00-00Z/manifest.json"
				}),
			}, "", nil)
	}).ListPage(ctx, "", listPageInputUnderAPrefix)
	neither := inventoryCfgWith(func(scope *s3inventory.Scope) {
		scope.InventoryManifestKey = ""
	})

	_, buildErr := newInventorySource(ctx, &neither, stubBuilder(nil, nil))

	require.Equal(t, "2026-11-05T00-00Z/1:1", afterThree)
	require.Equal(t, fixture.listed, all)
	require.Equal(t, fixture.listed[3:], rest)
	require.True(t, apperr.Is(emptyErr, apperr.CodeNotFound), emptyErr)
	require.True(t, apperr.Is(buildErr, apperr.CodeInvalidInput))
}

const (
	// drainInputAPrefix is the limit passed to drain in
	// TestS3Inventory_ReadsTheNewestCompleteReportUnderAPrefix.
	drainInputAPrefix = 3

	// listPageInputAPrefix is the limit passed to ListPage in
	// TestS3Inventory_ReadsTheNewestCompleteReportUnderAPrefix.
	listPageInputAPrefix = 3

	// listPageInputUnderAPrefix is the limit passed to ListPage in
	// TestS3Inventory_ReadsTheNewestCompleteReportUnderAPrefix.
	listPageInputUnderAPrefix = 2
)
