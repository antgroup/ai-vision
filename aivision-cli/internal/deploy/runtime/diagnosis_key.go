package runtime

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

const (
	storageModeEnv = "AIVISION_DIAGNOSIS_STORAGE_MODE"
	storageKeyEnv  = "AIVISION_DIAGNOSIS_STORAGE_KEY"
)

// ValidateDiagnosisStorage has no side effects. Commands for observing existing
// installations and the migration tool must be able to load old saved settings.
func (a *App) ValidateDiagnosisStorage() error {
	if _, present := a.Vars[storageModeEnv]; !present {
		// Custom blueprints may have no telemetry services at all.
		if a.BP.Component("signoz-ob") == nil || (a.BP.Metadata.Product != "aivision" && a.BP.Metadata.Name != "aivision-local") {
			return nil
		}
	}
	if a.Vars[storageModeEnv] != "split" {
		return fmt.Errorf("%s must be split, check the blueprint and saved overrides before upgrading", storageModeEnv)
	}
	if _, present := a.Vars[storageKeyEnv]; !present {
		return fmt.Errorf("blueprint is missing %s", storageKeyEnv)
	}
	key := a.Vars[storageKeyEnv]
	if key == "" && a.BP.Config.Vars[storageKeyEnv] != "" {
		return fmt.Errorf("%s override resolved to an empty value", storageKeyEnv)
	}
	if key != "" && (key != strings.TrimSpace(key) || strings.ContainsAny(key, "\r\n\x00") ||
		key == a.Vars["SIGNOZ_INGEST_INTERNAL_KEY"] || key == a.Vars["SIGNOZ_TRACE_DELETION_KEY"]) {
		return fmt.Errorf("%s requires a dedicated credential", storageKeyEnv)
	}
	return nil
}

// EnsureDiagnosisStorageKey runs only after upgrade checks and confirmation.
// The namespace secret survives an interrupted deployment before SaveVars.
// Keeping it separate also preserves the immutable deferred blueprint hash.
func (a *App) EnsureDiagnosisStorageKey() error {
	if err := a.ValidateDiagnosisStorage(); err != nil {
		return err
	}
	if _, present := a.Vars[storageModeEnv]; !present || a.BP.Config.Vars[storageKeyEnv] != "" {
		return nil
	}
	key, err := storageKey(filepath.Join(a.State.StateDir, "secrets"))
	if err != nil {
		return fmt.Errorf("prepare diagnosis discovery credential: %w", err)
	}
	a.Vars[storageKeyEnv] = key
	return a.ValidateDiagnosisStorage()
}

func storageKey(dir string) (string, error) {
	if err := os.MkdirAll(dir, 0700); err != nil {
		return "", err
	}
	if info, err := os.Lstat(dir); err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 {
		return "", errors.New("credential directory must be private")
	}
	path := filepath.Join(dir, "diagnosis-storage.key")
	if _, err := os.Lstat(path); errors.Is(err, os.ErrNotExist) {
		// Publish a complete key once, including for concurrent Compose casts.
		f, err := os.CreateTemp(dir, ".diagnosis-storage-*")
		if err != nil {
			return "", err
		}
		defer os.Remove(f.Name())
		var key [32]byte
		rand.Read(key[:])
		if _, err = f.WriteString(hex.EncodeToString(key[:])); err == nil {
			err = f.Sync()
		}
		if err = errors.Join(err, f.Close()); err != nil {
			return "", err
		}
		if err := os.Link(f.Name(), path); err != nil && !errors.Is(err, os.ErrExist) {
			return "", err
		}
		parent, err := os.Open(dir)
		if err != nil {
			return "", err
		}
		if err := errors.Join(parent.Sync(), parent.Close()); err != nil {
			return "", err
		}
	}
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Size() != 64 {
		return "", errors.New("restore the private diagnosis discovery credential")
	}
	data, err := os.ReadFile(path)
	if err != nil {
		return "", err
	}
	if _, err := hex.DecodeString(string(data)); err != nil {
		return "", errors.New("invalid diagnosis discovery credential")
	}
	return string(data), nil
}
