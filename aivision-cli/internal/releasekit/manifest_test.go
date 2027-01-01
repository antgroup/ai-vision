//go:build !windows

package releasekit

import (
	"strings"
	"testing"
)

func TestUpgradeChannelOrdering(t *testing.T) {
	ordered := []string{"0.7.0", "0.7.1", "0.8.1", "0.9.0-daily.20261231", "0.9.0-daily.20261231.2",
		"0.9.0-daily.20261231.10", "0.9.0-daily.20270101", "0.9.0-beta.2", "0.9.0-beta.10",
		"0.9.0-rc.1", "0.9.0-rc.11", "0.9.0", "0.10.0-daily.20270102", "1.0.0"}
	for i, version := range ordered {
		if versionParts(version) == nil || Compare(version, version) != 0 || upgradeCapable(version) != (i >= 3) {
			t.Fatalf("incorrect eligibility for %s", version)
		}
		if i > 0 && (Compare(ordered[i-1], version) >= 0 || Compare(version, ordered[i-1]) <= 0) {
			t.Fatalf("expected %s before %s", ordered[i-1], version)
		}
	}
	for _, version := range []string{"latest", "daily", "dev", "0.09.0", "0.9.0-dev.20261231.1", "0.9.0-daily", "0.9.0-daily.20260229", "0.9.0-daily.20261231.1", "0.9.0-rc.01", "0.9.0+build"} {
		if versionParts(version) != nil {
			t.Errorf("accepted invalid or floating version %q", version)
		}
	}
}

func TestUpgradeKitRejectsAmbiguousInputs(t *testing.T) {
	row := strings.Repeat("1", 64) + "  release-manifest.json\n"
	for _, list := range []string{"", row + row, "abc  release-manifest.json"} {
		if _, err := Checksum([]byte(list), "release-manifest.json"); err == nil {
			t.Fatal("missing, duplicate or malformed release checksum accepted")
		}
	}
	for _, input := range []string{"OB_IMAGE: old\nOB_IMAGE: new", "OB_IMAGE: old\n---\nOB_IMAGE: new", "OB_IMAGE: [one,two]"} {
		if _, err := ReadVars("fixture", []byte(input)); err == nil {
			t.Fatal("accepted ambiguous variables")
		}
	}
}
