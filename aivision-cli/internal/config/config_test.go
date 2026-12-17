package config

import (
	"os"
	"testing"
)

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
