package runtime

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestDiagnosisCredentialPreflightAndRecovery(t *testing.T) {
	a, err := datastoreApp(t, "aivision.yaml", nil)
	if err != nil {
		t.Fatal(err)
	}
	hash := a.deferredBlueprintHash()
	if err := a.ValidateDiagnosisStorage(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Lstat(a.State.StateDir); !os.IsNotExist(err) {
		t.Fatal("a read-only check changed deployment state")
	}
	if err := a.EnsureDiagnosisStorageKey(); err != nil {
		t.Fatal(err)
	}
	key := a.Vars[storageKeyEnv]
	if key == "" || key == a.Vars["SIGNOZ_INGEST_INTERNAL_KEY"] {
		t.Fatal("deployment must use a separate stable discovery credential")
	}
	if a.deferredBlueprintHash() != hash {
		t.Fatal("provisioning the capability changed the deferred installation identity")
	}
	path := filepath.Join(a.State.StateDir, "secrets", "diagnosis-storage.key")
	if info, err := os.Stat(path); err != nil || info.Mode().Perm() != 0600 {
		t.Fatal("discovery credential must be private")
	}
	// Simulate a new process after a crash between provisioning and saving vars.
	restart, err := NewApp(a.BP, NewLogger(false), false, false)
	if err != nil {
		t.Fatal(err)
	}
	if err := restart.EnsureDiagnosisStorageKey(); err != nil || restart.Vars[storageKeyEnv] != key {
		t.Fatal("retry lost the discovery credential")
	}
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	if err := restart.EnsureDiagnosisStorageKey(); err == nil {
		t.Fatal("reused exposed key material")
	}
}

func TestDiagnosisStorageRejectsUnusableOverrides(t *testing.T) {
	for _, overrides := range []map[string]string{
		{storageModeEnv: "legacy"},
		{storageModeEnv: ""},
		{storageKeyEnv: "discovery-credential", "SIGNOZ_INGEST_INTERNAL_KEY": "discovery-credential"},
		{storageKeyEnv: "discovery-credential", "SIGNOZ_TRACE_DELETION_KEY": "discovery-credential"},
		{storageKeyEnv: "discovery-credential\n"},
	} {
		a, err := datastoreApp(t, "aivision.yaml", overrides)
		if err != nil {
			t.Fatal(err)
		}
		if err := a.EnsureDiagnosisStorageKey(); err == nil || strings.Contains(err.Error(), "discovery-credential") {
			t.Fatal("invalid settings were accepted or disclosed")
		}
		if _, err := os.Lstat(a.State.StateDir); !os.IsNotExist(err) {
			t.Fatal("validation failure changed deployment state")
		}
	}
}
