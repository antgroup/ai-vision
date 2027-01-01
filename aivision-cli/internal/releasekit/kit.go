//go:build !windows

package releasekit

import (
	"bytes"
	"context"
	"crypto/sha256"
	"debug/buildinfo"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
)

const (
	checksums    = "SHA256SUMS"
	manifestName = "release-manifest.json"
	ceVars       = "release-images.vars.yaml"
	maxArchive   = 128 << 20
)

// Kit owns a private verified copy. The input directory may be read-only and
// stays outside both temporary cleanup and upgrade recovery cleanup.
type Kit struct {
	Manifest    *Manifest
	Overrides   map[string]string
	Source, Dir string
	Hashes      map[string]string
}

func (k *Kit) Binary() string { return filepath.Join(k.Dir, "aiv") }

// CopyChecked copies a regular file to a new private destination, if supplied,
// and returns the digest of exactly the bytes consumed.
func CopyChecked(src, dest string, limit int64) (string, error) {
	before, err := os.Lstat(src)
	if err != nil {
		return "", err
	}
	if !before.Mode().IsRegular() || before.Size() <= 0 || before.Size() > limit {
		return "", fmt.Errorf("expected a regular, bounded file: %s", src)
	}
	f, err := os.Open(src)
	if err != nil {
		return "", err
	}
	defer f.Close()
	if info, err := f.Stat(); err != nil || !os.SameFile(before, info) {
		return "", errors.New("release file changed during verification")
	}
	h := sha256.New()
	var writer io.Writer = h
	var out *os.File
	if dest != "" {
		out, err = os.OpenFile(dest, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if err != nil {
			return "", err
		}
		writer = io.MultiWriter(h, out)
	}
	n, err := io.Copy(writer, io.LimitReader(f, limit+1))
	if out != nil {
		err = errors.Join(err, out.Sync(), out.Close())
	}
	if err != nil {
		return "", err
	}
	if n != before.Size() {
		return "", errors.New("release file size changed during verification")
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func BinaryDigest(path string) (string, error) {
	return CopyChecked(path, "", maxArchive)
}

// Stage accepts the publisher's complete CE release assets. The binary always
// comes from the checked archive, never from an unverified loose executable.
func Stage(ctx context.Context, source, dir string) (*Kit, error) {
	archive, err := Archive(runtime.GOOS, runtime.GOARCH)
	if err != nil {
		return nil, err
	}
	k := &Kit{Source: source, Dir: dir, Hashes: map[string]string{}}
	sum := filepath.Join(dir, checksums)
	k.Hashes[checksums], err = CopyChecked(filepath.Join(source, checksums), sum, 256<<10)
	if err != nil {
		return nil, fmt.Errorf("use a complete --from-dir kit with SHA256SUMS and the CLI archive; release prepare strips both: %w", err)
	}
	list, err := os.ReadFile(sum)
	if err != nil {
		return nil, err
	}
	for _, asset := range []struct {
		name  string
		limit int64
	}{{manifestName, 2 << 20}, {ceVars, 2 << 20}, {archive, maxArchive}} {
		want, err := Checksum(list, asset.name)
		if err != nil {
			return nil, err
		}
		got, err := CopyChecked(filepath.Join(source, asset.name), filepath.Join(dir, asset.name), asset.limit)
		if err != nil {
			return nil, err
		}
		if got != want {
			return nil, fmt.Errorf("SHA-256 mismatch for %s", asset.name)
		}
		k.Hashes[asset.name] = got
	}
	raw, err := os.ReadFile(filepath.Join(dir, manifestName))
	if err != nil {
		return nil, err
	}
	data, err := os.ReadFile(filepath.Join(dir, ceVars))
	if err != nil {
		return nil, err
	}
	if uniqueObject(json.NewDecoder(bytes.NewReader(raw))) != nil {
		return nil, errors.New("invalid or ambiguous release manifest")
	}
	values, err := ReadVars(ceVars, data)
	if err != nil {
		return nil, err
	}
	k.Overrides, err = Overrides(ceVars, raw, values)
	if err != nil {
		return nil, err
	}
	k.Manifest, err = Installed(k.Overrides)
	if err != nil {
		return nil, err
	}
	values = components.NormalizeVars(values)
	if len(values) != 8 || values["OB_BACKEND"] != "oceanbase" || values["OB_IMAGE"] != k.Manifest.Databases["oceanbase"] {
		return nil, errors.New("expected official OceanBase CE release variables matching the manifest")
	}
	if !upgradeCapable(k.Manifest.Version) {
		return nil, fmt.Errorf("target %s predates aiv upgrade; use an upgrade-capable 0.9 or later kit or see docs/version-info.md", k.Manifest.Tag)
	}
	digest := sha256.New()
	if err := ExtractBinary(filepath.Join(dir, archive), k.Binary(), digest); err != nil {
		return nil, fmt.Errorf("extract release CLI: %w", err)
	}
	k.Hashes["aiv"] = hex.EncodeToString(digest.Sum(nil))
	loose := filepath.Join(source, "aiv")
	if _, err := os.Lstat(loose); !errors.Is(err, os.ErrNotExist) {
		got, err := BinaryDigest(loose)
		if err != nil || got != k.Hashes["aiv"] {
			return nil, errors.New("the kit's extracted aiv differs from the verified CLI archive")
		}
	}
	if err := VerifyCLIVersion(ctx, k.Binary(), k.Manifest.Version, 30*time.Second); err != nil {
		return nil, err
	}
	return k, nil
}

// CheckBuild binds a Go release executable to the manifest source when the
// build includes VCS metadata. The archive checksum remains mandatory.
func (k *Kit) CheckBuild() error {
	info, err := buildinfo.ReadFile(k.Binary())
	if err != nil || info.Path != "github.com/antgroup/ai-vision/aivision-cli" {
		return errors.New("the release archive does not contain the aiv CLI")
	}
	for _, setting := range info.Settings {
		if setting.Key == "vcs.revision" && setting.Value != k.Manifest.Source {
			return errors.New("CLI source revision differs from the release manifest")
		}
	}
	return nil
}

// Preserve copies only verified assets, excluding any private files adjacent
// to them. Check the original bytes again when resuming an interrupted upgrade.
func (k *Kit) Preserve(dir string) error {
	for name, want := range k.Hashes {
		path := filepath.Join(dir, name)
		got, err := CopyChecked(filepath.Join(k.Dir, name), path, maxArchive)
		if err != nil {
			return err
		}
		if got != want {
			return fmt.Errorf("staged %s changed before apply", name)
		}
	}
	if err := os.Chmod(filepath.Join(dir, "aiv"), 0700); err != nil {
		return err
	}
	d, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer d.Close()
	return d.Sync()
}

func (k *Kit) CheckPreserved(dir string) error {
	for name, want := range k.Hashes {
		got, err := CopyChecked(filepath.Join(dir, name), "", maxArchive)
		if err != nil || got != want {
			return fmt.Errorf("preserved %s differs from the requested release kit", name)
		}
	}
	return nil
}
