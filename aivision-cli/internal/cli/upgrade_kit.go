//go:build !windows

package cli

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// upgradeProtocol versions the handoff between the invoked CLI and the target
// CLI of a release bundle. Releases without `aiv upgrade` cannot answer it.
const upgradeProtocol = 1

const upgradeVarsFile = "release-images.vars.yaml"

type upgradeCapabilities struct {
	Protocol int `json:"upgrade_protocol"`
}

type upgradeManifest struct {
	Repository string                    `json:"source_repository"`
	Tag        string                    `json:"release_tag"`
	Version    string                    `json:"product_version"`
	Channel    string                    `json:"channel"`
	SourceSHA  string                    `json:"source_sha"`
	BuildID    string                    `json:"build_id"`
	Images     map[string]string         `json:"images"`
	Databases  map[string]string         `json:"databases"`
	Components map[string]map[string]any `json:"component_builds"`
}

// upgradeKit is a private, verified copy of one complete release bundle.
type upgradeKit struct {
	dir            string
	manifest       upgradeManifest
	overlay        map[string]string // five service pins and the release record
	manifestSHA256 string
	cliSHA256      string
	files          []string // publisher files needed to verify the kit again
}

func (k *upgradeKit) cli() string { return filepath.Join(k.dir, "aiv") }

// openUpgradeKit copies the bundle into stage and verifies only that copy, so
// nothing can change between the checks and their use.
func openUpgradeKit(source, stage string) (*upgradeKit, error) {
	archive, err := releaseArchive(runtime.GOOS, runtime.GOARCH)
	if err != nil {
		return nil, err
	}
	const manifest, checksums = "release-manifest.json", "SHA256SUMS"
	kit := &upgradeKit{dir: stage, files: []string{checksums, manifest, upgradeVarsFile, archive}}
	var list []byte
	for _, name := range kit.files {
		limit := int64(2 << 20)
		if name == archive {
			limit = 128 << 20
		}
		digest, err := copyBundleFile(filepath.Join(source, name), filepath.Join(stage, name), limit)
		if errors.Is(err, os.ErrNotExist) {
			return nil, fmt.Errorf("%s is not a complete release bundle: %s is missing. Download the original files of one release; a directory written by `aiv release prepare` is incomplete", source, name)
		}
		if err != nil {
			return nil, err
		}
		if name == checksums {
			if list, err = os.ReadFile(filepath.Join(stage, name)); err != nil {
				return nil, err
			}
			continue
		}
		expected, err := releaseChecksum(list, name)
		if err != nil {
			return nil, err
		}
		if digest != expected {
			return nil, fmt.Errorf("SHA-256 mismatch for %s", name)
		}
		if name == manifest {
			kit.manifestSHA256 = digest
		}
	}
	data, err := os.ReadFile(filepath.Join(stage, manifest))
	if err != nil {
		return nil, err
	}
	if kit.manifest, err = parseUpgradeManifest(data); err != nil {
		return nil, err
	}
	overlay, published, err := releaseOverlay(stage, upgradeVarsFile)
	if err != nil {
		return nil, err
	}
	if published["OB_BACKEND"] != "oceanbase" || published["OB_IMAGE"] == "" || published["OB_IMAGE"] != kit.manifest.Databases["oceanbase"] {
		return nil, fmt.Errorf("%s does not select the manifest's OceanBase CE database", upgradeVarsFile)
	}
	kit.overlay = overlay
	digest := sha256.New()
	if err := extractReleaseBinary(filepath.Join(stage, archive), kit.cli(), digest); err != nil {
		return nil, fmt.Errorf("extract release CLI: %w", err)
	}
	kit.cliSHA256 = hex.EncodeToString(digest.Sum(nil))
	return kit, nil
}

func parseUpgradeManifest(data []byte) (upgradeManifest, error) {
	var m upgradeManifest
	if json.Unmarshal(data, &m) != nil || m.Repository != officialReleaseRepository || m.Tag != "v"+m.Version ||
		m.SourceSHA == "" || m.BuildID == "" || len(m.Components["aivision-be"]) == 0 {
		return m, fmt.Errorf("release manifest does not identify a versioned %s release", officialReleaseRepository)
	}
	parsed, err := parseReleaseVersion(m.Version)
	if err != nil {
		return m, err
	}
	if channel := [...]string{"daily", "rc", "stable"}[parsed[3]]; m.Channel != channel {
		return m, fmt.Errorf("release manifest puts version %s in channel %q", m.Version, m.Channel)
	}
	return m, nil
}

// verifyCLI checks that the bundled CLI is the manifest's version and can take
// over the upgrade. It runs before the handoff and has no side effects.
func (k *upgradeKit) verifyCLI(ctx context.Context) error {
	if err := verifyStagedCLIVersion(ctx, k.cli(), k.manifest.Version, 30*time.Second); err != nil {
		return err
	}
	probe, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	cmd := exec.CommandContext(probe, k.cli(), "upgrade", "--capabilities")
	cmd.WaitDelay = time.Second
	report, err := cmd.Output()
	if probe.Err() != nil {
		return fmt.Errorf("check the bundled CLI: %w", probe.Err())
	}
	var capabilities upgradeCapabilities
	if err != nil || json.Unmarshal(report, &capabilities) != nil || capabilities.Protocol != upgradeProtocol {
		return fmt.Errorf("release %s does not support `aiv upgrade`. Choose a release whose CLI provides it, or follow the manual procedure in docs/version-info.md", k.manifest.Version)
	}
	return nil
}

func (k *upgradeKit) isRunning() (bool, error) {
	executable, err := os.Executable()
	if err != nil {
		return false, err
	}
	digest, err := fileSHA256(executable)
	return digest == k.cliSHA256, err
}

// handOff lets the target release apply its own rules. The child reads the
// verified copy instead of the caller's directory.
func (k *upgradeKit) handOff(args []string) error {
	child := exec.Command(k.cli(), slices.Concat([]string{"upgrade", "--apply"}, args, []string{"--from-dir", k.dir})...)
	child.Stdin, child.Stdout, child.Stderr = os.Stdin, os.Stdout, os.Stderr
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(signals)
	if err := child.Start(); err != nil {
		return err
	}
	done := make(chan error, 1)
	go func() { done <- child.Wait() }()
	for {
		select {
		case received := <-signals:
			_ = child.Process.Signal(received)
		case err := <-done:
			if err != nil {
				return fmt.Errorf("the bundled CLI stopped (%w); see its message above", err)
			}
			return nil
		}
	}
}

// preserve keeps the verified bundle for a retry after the caller's copy is gone.
func (k *upgradeKit) preserve(dir string) error {
	if err := os.RemoveAll(dir); err != nil {
		return err
	}
	if err := os.Mkdir(dir, 0o700); err != nil {
		return err
	}
	for _, name := range append(slices.Clone(k.files), "aiv") {
		if _, err := copyBundleFile(filepath.Join(k.dir, name), filepath.Join(dir, name), 128<<20); err != nil {
			return err
		}
	}
	return os.Chmod(filepath.Join(dir, "aiv"), 0o700)
}

// install replaces the permanent CLI with the installer that `aiv release
// prepare` ships: it stages next to the target, verifies, renames atomically
// and restores the previous file if the result does not check out.
func (k *upgradeKit) install(ctx context.Context, target string) error {
	script := filepath.Join(k.dir, "install-prepared-cli.sh")
	contents := strings.NewReplacer("@VERSION@", k.manifest.Version, "@SHA256@", k.cliSHA256).Replace(preparedInstaller)
	if err := os.WriteFile(script, []byte(contents), 0o600); err != nil {
		return err
	}
	cmd := exec.CommandContext(ctx, "sh", script, target)
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	if err := cmd.Run(); err != nil {
		return err
	}
	digest, err := fileSHA256(target)
	if err == nil && digest != k.cliSHA256 {
		err = fmt.Errorf("%s is not the release CLI after replacement", target)
	}
	return err
}

func copyBundleFile(source, destination string, limit int64) (string, error) {
	info, err := os.Stat(source)
	if err != nil {
		return "", err
	}
	if !info.Mode().IsRegular() || info.Size() < 1 || info.Size() > limit {
		return "", fmt.Errorf("%s is not a regular file of the expected size", source)
	}
	in, err := os.Open(source)
	if err != nil {
		return "", err
	}
	defer in.Close()
	out, err := os.OpenFile(destination, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		return "", err
	}
	digest := sha256.New()
	_, err = io.Copy(io.MultiWriter(out, digest), io.LimitReader(in, limit))
	return hex.EncodeToString(digest.Sum(nil)), errors.Join(err, out.Close())
}

func fileSHA256(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	digest := sha256.New()
	if _, err := io.Copy(digest, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(digest.Sum(nil)), nil
}

var upgradeVersion = regexp.MustCompile(`^(\d{1,9})\.(\d{1,9})\.(\d{1,9})(?:-(daily|rc)\.(\d{1,9})(?:\.(\d{1,9}))?)?$`)

// releaseVersion orders releases: major, minor, patch, channel (daily < rc <
// stable), then the snapshot date or candidate number and its revision.
type releaseVersion [6]int

func parseReleaseVersion(version string) (releaseVersion, error) {
	match := upgradeVersion.FindStringSubmatch(version)
	if match == nil {
		return releaseVersion{}, fmt.Errorf("version %q is not a Stable, RC or Daily release", version)
	}
	number := func(i int) int { n, _ := strconv.Atoi(match[i]); return n } // empty groups are zero
	channel := map[string]int{"daily": 0, "rc": 1, "": 2}[match[4]]
	return releaseVersion{number(1), number(2), number(3), channel, number(5), number(6)}, nil
}

func (v releaseVersion) compare(other releaseVersion) int { return slices.Compare(v[:], other[:]) }
