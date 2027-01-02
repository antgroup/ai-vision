package state

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"time"
)

// UpgradeRecord 只记录恢复所需的身份，不复制部署凭据。
type UpgradeRecord struct {
	Schema      int
	Source      string
	UpdatedAt   string
	Inputs      string
	Phase       string
	Target      string
	Binary      string
	Destination string
	Settings    string
	Containers  map[string]string
}

func (s *State) UpgradeDir() string {
	return filepath.Join(s.StateDir, "upgrade")
}

func (s *State) LoadUpgrade() (*UpgradeRecord, error) {
	dir, err := os.Lstat(s.UpgradeDir())
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil || !dir.IsDir() || dir.Mode().Perm() != 0700 {
		return nil, errors.New("invalid private recovery directory")
	}
	path := filepath.Join(s.UpgradeDir(), "upgrade-state.json")
	file, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil || !file.Mode().IsRegular() || file.Mode().Perm() != 0600 {
		return nil, errors.New("invalid upgrade journal")
	}
	b, err := os.ReadFile(path)
	var record UpgradeRecord
	if err != nil || json.Unmarshal(b, &record) != nil || record.Schema != 1 || record.Target == "" || record.Binary == "" {
		return nil, errors.New("cannot read upgrade journal")
	}
	return &record, nil
}

func (s *State) SaveUpgrade(r *UpgradeRecord) error {
	r.UpdatedAt = time.Now().UTC().Format(time.RFC3339Nano)
	return writePrivateJSON(s.UpgradeDir(), "upgrade-state.json", r)
}
