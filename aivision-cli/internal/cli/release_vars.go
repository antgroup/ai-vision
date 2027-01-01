//go:build !windows

package cli

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"

	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
	"gopkg.in/yaml.v3"
)

func writeUpgradeVars(stage, officialVars, baseVars string) ([]string, error) {
	asset, err := os.ReadFile(filepath.Join(stage, officialVars))
	if err != nil {
		return nil, err
	}
	release, err := releasekit.ReadVars(officialVars, asset)
	if err != nil {
		return nil, err
	}
	// A vars file overrides the last cast's saved settings. A previously used
	// private file may predate later overrides or credential rotations.
	if baseVars != "" {
		data, err := os.ReadFile(baseVars)
		if err != nil {
			return nil, fmt.Errorf("read --base-vars: %w", err)
		}
		if _, err := releasekit.ReadVars(baseVars, data); err != nil {
			return nil, fmt.Errorf("read --base-vars: %w", err)
		}
		if err := os.WriteFile(filepath.Join(stage, "original.vars.yaml"), data, 0600); err != nil {
			return nil, err
		}
	}
	manifest, err := os.ReadFile(filepath.Join(stage, "release-manifest.json"))
	if err != nil {
		return nil, err
	}
	overlay, err := releasekit.Overrides(officialVars, manifest, release)
	if err != nil {
		return nil, err
	}
	var pins []string
	for key, pin := range overlay {
		if key != releasekit.ManifestVar {
			pins = append(pins, key+"="+pin)
		}
	}
	data, err := yaml.Marshal(overlay)
	if err != nil {
		return nil, err
	}
	if err := os.WriteFile(filepath.Join(stage, "upgrade.vars.yaml"), data, 0600); err != nil {
		return nil, err
	}
	sort.Strings(pins)
	return pins, nil
}
