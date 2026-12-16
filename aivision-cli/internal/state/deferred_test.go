//go:build unix

package state

import (
	"os"
	"path/filepath"
	"testing"
)

func TestDeferredStateAndSecretsRemainSeparate(t *testing.T) {
	s := NewState(t.TempDir(), "test")
	if err := s.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	d := &DeferredDeployment{Version: 1, ID: "install", Phase: DBConfigRequired}
	if err := s.SaveDeferred(d); err != nil {
		t.Fatal(err)
	}
	if err := s.SaveDeferredSecrets(map[string]string{"password": "private"}, false); err != nil {
		t.Fatal(err)
	}
	loaded, err := s.LoadDeferred()
	if err != nil || loaded.Phase != DBConfigRequired {
		t.Fatalf("%v %v", loaded, err)
	}
	path := filepath.Join(s.StateDir, "secrets", "installation.json")
	if err := os.Chmod(path, 0644); err != nil {
		t.Fatal(err)
	}
	if _, err := s.DeferredSecrets(false); err == nil {
		t.Fatal("accepted publicly readable secrets")
	}
	if err := os.WriteFile(filepath.Join(s.StateDir, DeferredStateFile), []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := s.LoadDeferred(); err == nil {
		t.Fatal("accepted damaged state")
	}
}
