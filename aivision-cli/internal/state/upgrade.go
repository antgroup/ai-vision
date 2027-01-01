package state

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// UpgradeStage is the last durable step of an `aiv upgrade`. A record exists
// only once services may have been stopped.
type UpgradeStage string

const (
	// UpgradeApplying: services may be stopped or partly replaced.
	UpgradeApplying UpgradeStage = "applying"
	// UpgradeVerifying: every service was replaced and is being checked.
	UpgradeVerifying UpgradeStage = "verifying"
	// UpgradeCLIReplace: services and saved settings match the target; only
	// the permanent host CLI is left.
	UpgradeCLIReplace UpgradeStage = "cli_replace"
	UpgradeCompleted  UpgradeStage = "completed"
)

const (
	upgradeRecordFile   = "upgrade-state.json"
	upgradeOriginalFile = "original-vars.json"
)

// UpgradeService identifies one running container.
type UpgradeService struct {
	Image       string `json:"image"`
	ContainerID string `json:"container_id"`
	StartedAt   string `json:"started_at"`
}

// UpgradeRecord lets a retry resume the same upgrade. It holds no credentials;
// the pre-upgrade settings are kept separately in original-vars.json.
type UpgradeRecord struct {
	Schema             int                       `json:"schema"`
	Stage              UpgradeStage              `json:"stage"`
	Namespace          string                    `json:"namespace"`
	SourceVersion      string                    `json:"source_version"`
	TargetVersion      string                    `json:"target_version"`
	ManifestSHA256     string                    `json:"manifest_sha256"`
	CLISHA256          string                    `json:"cli_sha256"`
	OriginalVarsSHA256 string                    `json:"original_vars_sha256"`
	DatabaseImage      string                    `json:"database_image"`
	Before             map[string]UpgradeService `json:"before"`
	After              map[string]UpgradeService `json:"after,omitempty"`
	StartedAt          string                    `json:"started_at"`
	UpdatedAt          string                    `json:"updated_at"`
}

// Incomplete reports whether a retry must resume this record.
func (r *UpgradeRecord) Incomplete() bool { return r != nil && r.Stage != UpgradeCompleted }

// UpgradeDir holds the private recovery inputs of the last upgrade.
func (s *State) UpgradeDir() string { return filepath.Join(s.StateDir, "upgrade") }

// UpgradeOriginalVars is the path of the settings saved before the upgrade.
func (s *State) UpgradeOriginalVars() string {
	return filepath.Join(s.UpgradeDir(), upgradeOriginalFile)
}

func readPrivateFile(path string) ([]byte, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Mode().Perm()&0o077 != 0 {
		return nil, fmt.Errorf("%s must be a private regular file (mode 0600)", path)
	}
	return os.ReadFile(path)
}

// LoadUpgrade returns nil when no upgrade was ever started.
func (s *State) LoadUpgrade() (*UpgradeRecord, error) {
	data, err := readPrivateFile(filepath.Join(s.UpgradeDir(), upgradeRecordFile))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("read upgrade record: %w", err)
	}
	var record UpgradeRecord
	if err := json.Unmarshal(data, &record); err != nil {
		return nil, errors.New("invalid upgrade record")
	}
	switch record.Stage {
	case UpgradeApplying, UpgradeVerifying, UpgradeCLIReplace, UpgradeCompleted:
	default:
		return nil, errors.New("unknown upgrade stage")
	}
	if record.Schema != 1 || record.Namespace != s.Namespace {
		return nil, errors.New("the upgrade record belongs to another deployment or CLI version")
	}
	return &record, nil
}

// SaveUpgrade atomically commits the record. The caller holds the deployment lock.
func (s *State) SaveUpgrade(record *UpgradeRecord) error {
	record.UpdatedAt = time.Now().UTC().Format(time.RFC3339)
	return writePrivateJSON(s.UpgradeDir(), upgradeRecordFile, record)
}

// SaveUpgradeOriginal keeps the settings that were live before the upgrade and
// returns their digest for the record.
func (s *State) SaveUpgradeOriginal(vars map[string]string) (string, error) {
	if err := os.Mkdir(s.UpgradeDir(), 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return "", err
	}
	info, err := os.Lstat(s.UpgradeDir())
	if err != nil {
		return "", err
	}
	if !info.IsDir() || info.Mode().Perm() != 0o700 {
		return "", fmt.Errorf("%s must be a private directory (mode 0700)", s.UpgradeDir())
	}
	if err := writePrivateJSON(s.UpgradeDir(), upgradeOriginalFile, vars); err != nil {
		return "", err
	}
	data, err := os.ReadFile(s.UpgradeOriginalVars())
	if err != nil {
		return "", err
	}
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:]), nil
}

// LoadUpgradeOriginal returns the pre-upgrade settings bound to the record.
func (s *State) LoadUpgradeOriginal(record *UpgradeRecord) (map[string]string, error) {
	data, err := readPrivateFile(s.UpgradeOriginalVars())
	if err != nil {
		return nil, fmt.Errorf("read pre-upgrade settings: %w", err)
	}
	sum := sha256.Sum256(data)
	vars := map[string]string{}
	if hex.EncodeToString(sum[:]) != record.OriginalVarsSHA256 || json.Unmarshal(data, &vars) != nil {
		return nil, fmt.Errorf("%s changed since the upgrade started", s.UpgradeOriginalVars())
	}
	return vars, nil
}
