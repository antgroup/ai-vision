//go:build !windows

package releasekit

import (
	"bytes"
	"cmp"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
)

// Identity is also the release portion of /api/v1/version. A reused component
// has its own build identity, which can predate the product release.
type Identity struct {
	Version string `json:"product_version"`
	Channel string `json:"channel"`
	Source  string `json:"source_sha"`
	Build   string `json:"build_id"`
}

type Build struct {
	Schema           int             `json:"schema_version"`
	Component        string          `json:"component"`
	Version          string          `json:"product_version"`
	ComponentVersion json.RawMessage `json:"component_version"`
	Source           string          `json:"source_sha"`
	ID               string          `json:"build_id"`
	BuiltAt          string          `json:"built_at"`
	Channel          string          `json:"target_channel"`
	Dirty            *bool           `json:"dirty"`
}

type Manifest struct {
	Identity
	Repository string            `json:"source_repository"`
	Tag        string            `json:"release_tag"`
	Images     map[string]string `json:"images"`
	Databases  map[string]string `json:"databases"`
	Mirror     map[string]string `json:"data_backend_mirror"`
	Builds     map[string]Build  `json:"component_builds"`
}

var (
	dailySuffix   = regexp.MustCompile(`^daily\.([0-9]{8})(?:\.([2-9]|[1-9][0-9]+))?$`)
	numeric       = regexp.MustCompile(`^[0-9]+$`)
	buildVersion  = regexp.MustCompile(`^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?$`)
	sourcePattern = regexp.MustCompile(`^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$`)
	idPattern     = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$`)
	digestPattern = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
)

// Formal prereleases such as beta.2 and rc.1 share the RC channel.
// The publisher reserves Daily dates and Dev labels for generated builds.
func versionParts(version string) []string {
	if len(version) > 64 || !buildVersion.MatchString(version) {
		return nil
	}
	base, suffix, _ := strings.Cut(version, "-")
	parts := strings.Split(base, ".")
	label, _, _ := strings.Cut(suffix, ".")
	switch label {
	case "":
		return append(parts, "stable")
	case "dev":
		return nil
	case "daily":
		matches := dailySuffix.FindStringSubmatch(suffix)
		if matches == nil {
			return nil
		}
		date, err := time.Parse("20060102", matches[1])
		if err != nil || date.Year() == 0 {
			return nil
		}
		parts = append(parts, "daily", matches[1])
		if matches[2] != "" {
			parts = append(parts, matches[2])
		}
		return parts
	default:
		parts = append(parts, "rc")
		for _, item := range strings.Split(suffix, ".") {
			if numeric.MatchString(item) && len(item) > 1 && item[0] == '0' {
				return nil
			}
			parts = append(parts, item)
		}
		return parts
	}
}

// Include the first Daily and RC builds of the 0.9 release cycle.
func upgradeCapable(version string) bool {
	return Compare(version, "0.9.0") >= 0 || strings.HasPrefix(version, "0.9.0-")
}

// Compare orders validated releases by base version, then Daily, RC, Stable.
// Comparing digit counts first avoids integer overflow for large revisions.
func Compare(a, b string) int {
	return slices.CompareFunc(versionParts(a), versionParts(b), func(x, y string) int {
		xn, yn := numeric.MatchString(x), numeric.MatchString(y)
		switch {
		case xn && yn:
			return cmp.Or(cmp.Compare(len(x), len(y)), cmp.Compare(x, y))
		case xn:
			return -1
		case yn:
			return 1
		default:
			return cmp.Compare(x, y)
		}
	})
}

func validComponentVersion(raw json.RawMessage) bool {
	var version string
	return string(raw) == "null" || json.Unmarshal(raw, &version) == nil && buildVersion.MatchString(version)
}

func cleanBuild(b Build, name string) bool {
	_, err := time.Parse(time.RFC3339Nano, b.BuiltAt)
	return b.Schema == 1 && b.Component == name && b.Dirty != nil && !*b.Dirty &&
		buildVersion.MatchString(b.Version) && validComponentVersion(b.ComponentVersion) &&
		sourcePattern.MatchString(b.Source) && idPattern.MatchString(b.ID) && b.ID != "unknown" && err == nil &&
		slices.Contains([]string{"daily", "rc", "stable", "dev"}, b.Channel)
}

// The backend refuses duplicate keys even if the last value is correct.
func uniqueObject(d *json.Decoder) error {
	token, err := d.Token()
	if err != nil {
		return err
	}
	if token != json.Delim('{') && token != json.Delim('[') {
		return nil
	}
	seen := map[string]bool{}
	for d.More() {
		if token == json.Delim('{') {
			key, err := d.Token()
			if err != nil {
				return err
			}
			name, ok := key.(string)
			if !ok || seen[name] {
				return errors.New("ambiguous release metadata")
			}
			seen[name] = true
		}
		if err := uniqueObject(d); err != nil {
			return err
		}
	}
	_, err = d.Token()
	return err
}

// Installed verifies exactly the identity consumed by the version API and the
// deployment's own pins, even when called on a saved pre-upgrade snapshot.
func Installed(vars map[string]string) (*Manifest, error) {
	const limit = 64 << 10
	encoded := vars[ManifestVar]
	if len(encoded) > base64.StdEncoding.EncodedLen(limit) {
		return nil, errors.New("oversized release manifest")
	}
	raw, err := base64.StdEncoding.Strict().DecodeString(encoded)
	var m Manifest
	if err != nil || len(raw) > limit || base64.StdEncoding.EncodeToString(raw) != encoded ||
		json.Unmarshal(raw, &m) != nil || uniqueObject(json.NewDecoder(bytes.NewReader(raw))) != nil {
		return nil, errors.New("invalid or missing release manifest")
	}
	parts := versionParts(m.Version)
	if parts == nil || parts[3] != m.Channel || m.Tag != "v"+m.Version || m.Repository != Repository ||
		!sourcePattern.MatchString(m.Source) || !idPattern.MatchString(m.Build) || m.Build == "unknown" {
		return nil, errors.New("expected a fixed official Stable, RC or Daily release identity")
	}
	if len(m.Images) != 5 || len(m.Builds) != 4 || len(m.Databases) != 2 {
		return nil, errors.New("incomplete release image or build inventory")
	}
	for key, c := range components.ServiceImageComponents() {
		ref := m.Images[c.DockerName]
		digest, ok := strings.CutPrefix(ref, components.ProductImageRegistry+"/"+c.ID+"@")
		if !ok || !digestPattern.MatchString(digest) || vars[key] != ref {
			return nil, fmt.Errorf("%s image differs from the official manifest pin", c.ID)
		}
		if c.ID == "data-backend" {
			if !maps.Equal(m.Mirror, map[string]string{"mirror_ref": ref, "upstream_ref": "ghcr.io/ob-labs/signoz-ob@" + digest}) {
				return nil, errors.New("invalid data-backend mirror identity")
			}
		} else if !cleanBuild(m.Builds[c.DockerName], c.DockerName) {
			return nil, fmt.Errorf("invalid %s component build", c.ID)
		}
	}
	for backend, repo := range map[string]string{"oceanbase": "oceanbase/oceanbase-ce", "seekdb": "oceanbase/seekdb"} {
		digest, ok := strings.CutPrefix(m.Databases[backend], repo+"@")
		if !ok || !digestPattern.MatchString(digest) {
			return nil, errors.New("invalid release database inventory")
		}
	}
	return &m, nil
}
