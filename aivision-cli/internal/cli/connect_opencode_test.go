//go:build !windows && !native_distribution

package cli

import (
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/config"
)

func TestConnectPreservesOpenCodeConfigOverride(t *testing.T) {
	python, err := resolvePython("")
	if err != nil {
		t.Fatal(err)
	}

	const agentUUID = "b825a737-e2bc-4a30-b0d4-821b7e6713e6"
	const installer = `import argparse
import json
import os
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--agent")
parser.add_argument("--config-dir", default="")
parser.add_argument("--dry-run", action="store_true")
args, _ = parser.parse_known_args()
agent = "opencode" if args.agent == "ocd" else args.agent
if args.dry_run:
    config_dir = args.config_dir or os.environ["AIV_TEST_HOST_DIR"]
    if not args.config_dir and agent == "opencode" and os.environ["OPENCODE_CONFIG"]:
        config_dir = str(Path(os.environ["OPENCODE_CONFIG"]).parent)
    product = {"opencode": "OpenCode", "codex": "Codex"}[agent]
    print(json.dumps({"ready": True, "agent": agent, "agent_product": product,
                      "config_dir": config_dir, "collection_mode": "full"}))
else:
    Path(os.environ["AIV_TEST_CONFIG_ARG"]).write_text(args.config_dir, encoding="utf-8")
`
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		respond := func(data any) { _ = json.NewEncoder(w).Encode(map[string]any{"code": 0, "data": data}) }
		switch r.URL.Path {
		case "/api/public/onboarding/scripts/connect":
			_, _ = io.WriteString(w, installer)
		case "/api/v1/auth/csrf":
			http.SetCookie(w, &http.Cookie{Name: "csrftoken", Value: "csrf", Path: "/"})
			respond(map[string]any{})
		case "/api/v1/spaces/team/agents/create":
			var data map[string]string
			if err := json.NewDecoder(r.Body).Decode(&data); err != nil {
				http.Error(w, err.Error(), http.StatusBadRequest)
				return
			}
			data["agent_uuid"] = agentUUID
			respond(data)
		case "/api/v1/spaces/team/agents/" + agentUUID + "/installation-tokens":
			respond(map[string]string{"agent_uuid": agentUUID, "space_id": "team",
				"installation_token": "aiv-install-ticket", "base_url": "http://" + r.Host})
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()

	root := t.TempDir()
	hostDir := filepath.Join(root, "host")
	override := filepath.Join(root, "custom", "profile.jsonc")
	explicitDir := filepath.Join(root, "explicit")
	for _, tc := range []struct {
		name, agent, canonical, envOverride, explicit, wantArg, wantSaved string
	}{
		{"override", "opencode", "opencode", override, "", "", filepath.Dir(override)},
		{"alias override", "ocd", "opencode", override, "", "", filepath.Dir(override)},
		{"explicit directory", "opencode", "opencode", override, explicitDir, explicitDir, explicitDir},
		{"without override", "opencode", "opencode", "", "", hostDir, hostDir},
		{"other agent", "codex", "codex", override, "", hostDir, hostDir},
	} {
		t.Run(tc.name, func(t *testing.T) {
			clientDir := t.TempDir()
			configArg := filepath.Join(clientDir, "config-dir-argument")
			t.Setenv(config.EnvConfigDir, clientDir)
			t.Setenv(config.EnvProfile, "")
			t.Setenv("AIV_TEST_HOST_DIR", hostDir)
			t.Setenv("AIV_TEST_CONFIG_ARG", configArg)
			t.Setenv("OPENCODE_CONFIG", tc.envOverride)
			profiles, err := config.Load()
			if err != nil {
				t.Fatal(err)
			}
			profiles.Set(config.DefaultName, config.Profile{
				Endpoint: server.URL,
				SpaceID:  "team",
				Account:  &config.Account{ID: "account"},
			})
			if err := profiles.Save(); err != nil {
				t.Fatal(err)
			}

			args := []string{tc.agent, "--python", python}
			if tc.explicit != "" {
				args = append(args, "--config-dir", tc.explicit)
			}
			if err := cmdConnect(args); err != nil {
				t.Fatal(err)
			}
			gotArg, err := os.ReadFile(configArg)
			if err != nil {
				t.Fatal(err)
			}
			if string(gotArg) != tc.wantArg {
				t.Errorf("installer --config-dir = %q, want %q", gotArg, tc.wantArg)
			}
			profiles, err = config.Load()
			if err != nil {
				t.Fatal(err)
			}
			profile, _ := profiles.Get("")
			if saved := profile.Spaces["team"].Agents[tc.canonical].ConfigDir; saved != tc.wantSaved {
				t.Errorf("saved config directory = %q, want %q", saved, tc.wantSaved)
			}
		})
	}
}
