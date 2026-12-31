//go:build !windows

package upgrade

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

const (
	recordName   = "upgrade-state.json"
	snapshotName = "original-vars.json"
	stopping     = "stopping"
	applying     = "applying"
	verifying    = "verifying"
	cliReplace   = "cli_replace"
	completed    = "completed"
)

type record struct {
	Schema       int                  `json:"schema"`
	Driver       string               `json:"driver"`
	Datastore    string               `json:"datastore"`
	Namespace    string               `json:"namespace"`
	StateDir     string               `json:"state_dir"`
	Source       *releasekit.Manifest `json:"source"`
	SourceIDs    map[string]string    `json:"source_container_ids,omitempty"`
	Target       *releasekit.Manifest `json:"target"`
	Database     string               `json:"database_image"`
	DatabaseID   string               `json:"database_image_id"`
	OriginalMeta *state.DeployMeta    `json:"original_meta"`
	TargetMeta   *state.DeployMeta    `json:"target_meta,omitempty"`
	OriginalSHA  string               `json:"original_vars_sha256"`
	Kit          string               `json:"kit"`
	Hashes       map[string]string    `json:"sha256"`
	Stage        string               `json:"stage"`
	Started      time.Time            `json:"started_at"`
	Updated      time.Time            `json:"updated_at"`
}

func (r *record) dir() string { return filepath.Join(r.StateDir, "upgrade") }

func privateFile(path string) ([]byte, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 {
		return nil, fmt.Errorf("expected a private regular file at %s", path)
	}
	return os.ReadFile(path)
}

// Check the original overrides, *not* just a version string, before allowing
// stopped containers or the split between a successful cast and persistence.
func loadRecord(s *state.State, kit *releasekit.Kit, meta *state.DeployMeta, saved map[string]string) (*record, map[string]string, error) {
	dir := filepath.Join(s.StateDir, "upgrade")
	if info, err := os.Lstat(dir); !errors.Is(err, os.ErrNotExist) && (err != nil || !info.IsDir() || info.Mode().Perm() != 0700) {
		return nil, nil, errors.New("expected private state/upgrade directory (0700)")
	}
	var r record
	raw, err := privateFile(filepath.Join(dir, recordName))
	if err == nil {
		if json.Unmarshal(raw, &r) != nil || r.Schema != 1 || r.Namespace != s.Namespace ||
			r.StateDir != s.StateDir || r.Driver != "docker" || r.Datastore != "oceanbase" || r.Source == nil || r.Target == nil ||
			r.OriginalMeta == nil || r.Started.IsZero() || r.Updated.IsZero() {
			return nil, nil, errors.New("invalid recovery record; restore the original deployment metadata")
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return nil, nil, err
	}
	if err != nil || r.Stage == completed {
		source, err := releasekit.Installed(components.NormalizeVars(saved))
		if err != nil {
			return nil, nil, fmt.Errorf("%w; see docs/version-info.md", err)
		}
		return &record{Schema: 1, Driver: "docker", Datastore: "oceanbase", Namespace: s.Namespace,
			StateDir: s.StateDir, Source: source, Target: kit.Manifest, OriginalMeta: meta, Hashes: kit.Hashes}, saved, nil
	}
	switch r.Stage {
	case stopping, applying:
		if r.TargetMeta != nil {
			return nil, nil, errors.New("unexpected applied metadata during recovery")
		}
	case verifying, cliReplace:
		if r.TargetMeta == nil || !sameInstance(r.OriginalMeta, r.TargetMeta) {
			return nil, nil, errors.New("missing or drifted target metadata during recovery")
		}
	default:
		return nil, nil, errors.New("unknown interrupted upgrade stage")
	}
	if !reflect.DeepEqual(r.Target, kit.Manifest) || !maps.Equal(r.Hashes, kit.Hashes) {
		return nil, nil, fmt.Errorf("interrupted upgrade to %s; retry that exact kit or restore the pre-upgrade backup", r.Target.Tag)
	}
	if filepath.Dir(r.Kit) != dir || !strings.HasPrefix(filepath.Base(r.Kit), "kit-") {
		return nil, nil, errors.New("invalid recovery kit path")
	}
	if info, err := os.Lstat(r.Kit); err != nil || !info.IsDir() || info.Mode().Perm() != 0700 {
		return nil, nil, errors.New("restore the preserved private release kit")
	}
	if err := kit.CheckPreserved(r.Kit); err != nil {
		return nil, nil, err
	}
	original, err := privateFile(filepath.Join(dir, snapshotName))
	var vars map[string]string
	if err != nil || fmt.Sprintf("%x", sha256.Sum256(original)) != r.OriginalSHA || json.Unmarshal(original, &vars) != nil {
		return nil, nil, errors.New("missing or changed original-vars.json")
	}
	source, err := releasekit.Installed(components.NormalizeVars(vars))
	if err != nil || !reflect.DeepEqual(source, r.Source) || r.Database == "" || r.DatabaseID == "" ||
		(!reflect.DeepEqual(meta, r.OriginalMeta) && !reflect.DeepEqual(meta, r.TargetMeta)) {
		return nil, nil, errors.New("deployment identity differs from the interrupted upgrade")
	}
	return &r, vars, nil
}

func sameInstance(before, after *state.DeployMeta) bool {
	expected := *before
	expected.DeployedAt = after.DeployedAt
	return after.DeployedAt != "" && reflect.DeepEqual(&expected, after)
}

func (r *record) advance(stage string) error {
	next := *r
	next.Stage, next.Updated = stage, time.Now().UTC()
	if err := state.WritePrivateJSON(r.dir(), recordName, &next); err != nil {
		return fmt.Errorf("save upgrade stage %s: %w", stage, err)
	}
	*r = next
	return nil
}

func (r *record) begin(kit *releasekit.Kit, original map[string]string) error {
	if err := os.Mkdir(r.dir(), 0700); err != nil && !errors.Is(err, os.ErrExist) {
		return err
	}
	info, err := os.Lstat(r.dir())
	if err != nil || !info.IsDir() || info.Mode().Perm() != 0700 {
		return errors.New("expected private state/upgrade directory (0700)")
	}
	r.Kit, err = os.MkdirTemp(r.dir(), "kit-")
	if err != nil {
		return err
	}
	if err := kit.Preserve(r.Kit); err != nil {
		os.RemoveAll(r.Kit)
		return err
	}
	if err := state.WritePrivateJSON(r.dir(), snapshotName, original); err != nil {
		os.RemoveAll(r.Kit)
		return err
	}
	raw, err := privateFile(filepath.Join(r.dir(), snapshotName))
	if err != nil {
		return err
	}
	r.OriginalSHA = fmt.Sprintf("%x", sha256.Sum256(raw))
	r.Started = time.Now().UTC()
	return r.advance(stopping)
}

// Do not use rename to silently bypass a read-only file. Both updates are
// atomic and a crash between them can be resumed from the verifying record.
func replaceState(dir, name string, value any) error {
	path := filepath.Join(dir, name)
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0200 == 0 {
		return fmt.Errorf("state/%s is not writable", name)
	}
	f, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err != nil {
		return err
	}
	if err := f.Close(); err != nil {
		return err
	}
	return state.WritePrivateJSON(dir, name, value)
}

func (r *record) persist(s *state.State, vars map[string]string) error {
	if err := replaceState(s.StateDir, "meta.json", r.TargetMeta); err != nil {
		return err
	}
	return replaceState(s.StateDir, "vars.json", vars)
}

func (r *record) verifyState(s *state.State, vars map[string]string) error {
	got, err := s.LoadVars()
	if err != nil || !maps.Equal(got, vars) {
		return errors.New("persisted state/vars.json differs from verified release pins or private settings")
	}
	meta, err := deploymentMeta(s)
	if err != nil || !reflect.DeepEqual(meta, r.TargetMeta) {
		return errors.New("persisted state/meta.json differs from the verified instance")
	}
	return nil
}
