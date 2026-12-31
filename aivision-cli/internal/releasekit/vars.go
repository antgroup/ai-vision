//go:build !windows

package releasekit

import (
	"bytes"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"reflect"
	"strings"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"gopkg.in/yaml.v3"
)

func ScalarVars(path string, values map[string]any) (map[string]string, error) {
	out := map[string]string{}
	for k, v := range values {
		switch t := v.(type) {
		case nil:
			out[k] = ""
		case string:
			out[k] = t
		case bool, int, int64, float64:
			out[k] = fmt.Sprint(t)
		default:
			return nil, fmt.Errorf("vars file %s: %s must be a scalar", path, k)
		}
	}
	return out, nil
}

const ManifestVar = "AIVISION_RELEASE_MANIFEST_BASE64"

// Use the deployment parser's scalar conversion and reject trailing documents
// when writing a new private file; silently dropping one could discard settings.
func ReadVars(path string, data []byte) (map[string]string, error) {
	decoder := yaml.NewDecoder(bytes.NewReader(data))
	var values map[string]any
	if err := decoder.Decode(&values); err != nil && !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("%s must contain a flat YAML mapping with unique keys", path)
	}
	if err := decoder.Decode(new(any)); !errors.Is(err, io.EOF) {
		return nil, fmt.Errorf("%s must contain only one YAML document", path)
	}
	return ScalarVars(path, values)
}

// Overrides selects only service pins and the verified release record.
// The installed instance supplies every private setting and its database.
func Overrides(officialVars string, manifest []byte, release map[string]string) (map[string]string, error) {
	overlay := map[string]string{}
	embedded, err := base64.StdEncoding.DecodeString(release[ManifestVar])
	var trusted, supplied map[string]any
	if err != nil || json.Unmarshal(manifest, &trusted) != nil || json.Unmarshal(embedded, &supplied) != nil || !reflect.DeepEqual(trusted, supplied) {
		return nil, fmt.Errorf("%s does not match release-manifest.json", ManifestVar)
	}
	images, ok := trusted["images"].(map[string]any)
	if !ok {
		return nil, errors.New("release manifest is missing image pins")
	}
	for key, component := range components.ServiceImageComponents() {
		roleKey := components.DisplayVar(key)
		pin, legacy := release[key]
		if rolePin, present := release[roleKey]; present {
			if legacy && rolePin != pin {
				return nil, fmt.Errorf("%s has conflicting %s and %s", officialVars, key, roleKey)
			}
			pin = rolePin
		}
		prefix := components.ProductImageRegistry + "/" + component.ID + "@sha256:"
		digest, prefixed := strings.CutPrefix(pin, prefix)
		if !prefixed || len(digest) != 64 || strings.ToLower(digest) != digest || images[component.DockerName] != pin {
			return nil, fmt.Errorf("%s requires the manifest's official digest for %s", officialVars, key)
		}
		if _, err := hex.DecodeString(digest); err != nil {
			return nil, fmt.Errorf("invalid image digest for %s", key)
		}
		// Emit keys understood by older CLIs too.
		overlay[key] = pin
	}
	overlay[ManifestVar] = release[ManifestVar]
	return overlay, nil
}
