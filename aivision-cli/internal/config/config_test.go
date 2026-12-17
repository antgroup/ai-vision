package config

import (
	"os"
	"testing"
)

func TestSyncEnvFilePreservesOtherConfigShellBlock(t *testing.T) {
	for _, shell := range []string{"bash", "zsh", "fish"} {
		t.Run(shell, func(t *testing.T) {
			home := t.TempDir()
			t.Setenv("HOME", home)
			t.Setenv("USERPROFILE", home)
			t.Setenv("SHELL", shell)
			t.Setenv(EnvConfigDir, "")
			rc, err := InstallShellBlock()
			if err != nil {
				t.Fatal(err)
			}
			before, err := os.ReadFile(rc)
			if err != nil {
				t.Fatal(err)
			}

			t.Setenv(EnvConfigDir, t.TempDir())
			_, _, removedRC, err := SyncEnvFile(&File{})
			if err != nil {
				t.Fatal(err)
			}
			after, err := os.ReadFile(rc)
			if err != nil {
				t.Fatal(err)
			}
			if string(after) != string(before) || removedRC != "" {
				t.Fatalf("logout changed another configuration's shell block or reported removal: %q", removedRC)
			}
		})
	}
}

func TestDeleteActiveProfileSelectsValidRemainingProfile(t *testing.T) {
	f := &File{
		Profiles: map[string]Profile{
			"work": {},
			"lab":  {},
		},
		ActiveProfile: "work",
	}

	if !f.Delete("work") {
		t.Fatal("active profile was not deleted")
	}
	if got := f.Active(); got != "lab" {
		t.Fatalf("active profile = %q, want %q", got, "lab")
	}
	if _, ok := f.Profiles["work"]; ok {
		t.Fatal("deleted profile remains configured")
	}
	if _, ok := f.Profiles["lab"]; !ok {
		t.Fatal("remaining profile was removed")
	}
}

func TestDeleteLastProfileClearsActiveProfile(t *testing.T) {
	f := &File{
		Profiles:      map[string]Profile{"work": {}},
		ActiveProfile: "work",
	}

	if !f.Delete("work") {
		t.Fatal("active profile was not deleted")
	}
	if got := f.Active(); got != "" {
		t.Fatalf("active profile = %q, want empty", got)
	}
	if len(f.Profiles) != 0 {
		t.Fatalf("remaining profiles = %d, want 0", len(f.Profiles))
	}
}

func TestLoadRepairsDanglingActiveProfile(t *testing.T) {
	t.Setenv(EnvConfigDir, t.TempDir())
	raw := `{"activeProfile":"default","profiles":{"lab":{"endpoint":"https://lab.test"}}}`
	if err := os.WriteFile(Path(), []byte(raw), 0600); err != nil {
		t.Fatal(err)
	}

	f, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if got := f.Active(); got != "lab" {
		t.Fatalf("active profile = %q, want %q", got, "lab")
	}
}
