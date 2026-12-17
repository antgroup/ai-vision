package cli

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/config"
)

func TestLogoutActiveProfileSelectsRemainingProfile(t *testing.T) {
	root := t.TempDir()
	t.Setenv(config.EnvConfigDir, filepath.Join(root, "client"))
	t.Setenv("HOME", filepath.Join(root, "home"))
	t.Setenv(config.EnvProfile, "")
	t.Setenv(config.EnvEndpoint, "")
	t.Setenv(config.EnvSpaceID, "")
	t.Setenv(config.EnvSpaceKey, "")
	t.Setenv(config.EnvAgentProduct, "")

	if err := config.Update(context.Background(), func(f *config.File) error {
		f.Set("work", config.Profile{
			Endpoint:     "https://work.test",
			SpaceID:      "space-work",
			SpaceKey:     "sk-aiv-work-secret",
			AgentProduct: "codex",
		})
		f.Set("lab", config.Profile{
			Endpoint:     "https://lab.test",
			SpaceID:      "space-lab",
			SpaceKey:     "sk-aiv-lab-secret",
			AgentProduct: "claude-code",
		})
		f.ActiveProfile = "work"
		return nil
	}); err != nil {
		t.Fatal(err)
	}

	if err := cmdAuth([]string{"logout", "--profile", "work"}); err != nil {
		t.Fatalf("logout active profile: %v", err)
	}

	cfg, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	if got := cfg.Active(); got != "lab" {
		t.Fatalf("active profile after logout = %q, want %q", got, "lab")
	}
	if _, ok := cfg.Profiles["work"]; ok {
		t.Fatal("logged-out profile remains configured")
	}
	if _, ok := cfg.Profiles["lab"]; !ok {
		t.Fatal("remaining profile was removed")
	}

	client, err := (&commonFlags{}).client()
	if err != nil {
		t.Fatalf("implicit profile query setup: %v", err)
	}
	if client.Endpoint != "https://lab.test" || client.SpaceID != "space-lab" || client.AgentProduct != "claude-code" {
		t.Fatalf("implicit profile resolved to %#v, want lab profile", client)
	}

	envFile, err := os.ReadFile(config.EnvFilePath())
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(envFile), "AIVISION_PROFILE='lab'") {
		t.Fatalf("env.sh was not refreshed for the remaining profile:\n%s", envFile)
	}

	if err := cmdAuth([]string{"logout", "--profile", "lab"}); err != nil {
		t.Fatalf("logout last profile: %v", err)
	}
	cfg, err = config.Load()
	if err != nil {
		t.Fatal(err)
	}
	if got := cfg.Active(); got != "" {
		t.Fatalf("active profile after last logout = %q, want empty", got)
	}
	if len(cfg.Profiles) != 0 {
		t.Fatalf("remaining profiles = %d, want 0", len(cfg.Profiles))
	}

	raw, err := os.ReadFile(config.Path())
	if err != nil {
		t.Fatal(err)
	}
	var onDisk struct {
		ActiveProfile string                     `json:"activeProfile"`
		Profiles      map[string]json.RawMessage `json:"profiles"`
	}
	if err := json.Unmarshal(raw, &onDisk); err != nil {
		t.Fatal(err)
	}
	if onDisk.ActiveProfile != "" {
		t.Fatalf("persisted activeProfile = %q, want empty:\n%s", onDisk.ActiveProfile, raw)
	}

	if _, err := (&commonFlags{}).client(); err == nil || !strings.Contains(err.Error(), "aiv auth login") {
		t.Fatalf("implicit query after last logout = %v, want login guidance", err)
	}
}
