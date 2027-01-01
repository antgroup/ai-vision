//go:build !windows

package cli

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
	"gopkg.in/yaml.v3"
)

func makeUpgradeFixture(t *testing.T, targetVersion string) (bundleDir, workdir, namespace, cliTarget string, targetIDs map[string]string) {
	t.Helper()
	root := t.TempDir()
	bundleDir = filepath.Join(root, "bundle-"+targetVersion)
	workdir = filepath.Join(root, "workdir")
	namespace = "drill"
	cliTarget = filepath.Join(root, "bin", "aiv")
	if err := os.MkdirAll(bundleDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Dir(cliTarget), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(cliTarget, []byte("old-cli"), 0o755); err != nil {
		t.Fatal(err)
	}

	images := map[string]string{}
	overlay := map[string]string{}
	targetIDs = map[string]string{}
	idx := 1
	for legacyKey, comp := range components.ServiceImageComponents() {
		digest := strings.Repeat(fmt.Sprintf("%x", idx), 64)
		pin := components.ProductImageRegistry + "/" + comp.ID + "@sha256:" + digest
		images[comp.DockerName] = pin
		overlay[legacyKey] = pin
		targetIDs[comp.ID] = "sha256:target-" + comp.ID + "-" + targetVersion
		idx++
	}
	manifest := map[string]any{
		"source_repository": officialReleaseRepository,
		"release_tag":       "v" + targetVersion,
		"product_version":   targetVersion,
		"images":            images,
	}
	manifestRaw, err := json.MarshalIndent(manifest, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	overlay[releaseManifestVar] = base64.StdEncoding.EncodeToString(manifestRaw)
	varsRaw, err := yaml.Marshal(overlay)
	if err != nil {
		t.Fatal(err)
	}
	cliRaw := []byte("#!/bin/sh\necho aiv " + targetVersion + "\n")
	if err := os.WriteFile(filepath.Join(bundleDir, "release-manifest.json"), manifestRaw, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(bundleDir, "upgrade.vars.yaml"), varsRaw, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(bundleDir, "aiv"), cliRaw, 0o700); err != nil {
		t.Fatal(err)
	}
	sumLine := func(name string, data []byte) string {
		sum := sha256.Sum256(data)
		return hex.EncodeToString(sum[:]) + "  " + name
	}
	sums := strings.Join([]string{
		sumLine("release-manifest.json", manifestRaw),
		sumLine("upgrade.vars.yaml", varsRaw),
		sumLine("aiv", cliRaw),
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(bundleDir, "SHA256SUMS"), []byte(sums), 0o600); err != nil {
		t.Fatal(err)
	}

	st := state.NewState(workdir, namespace)
	if err := st.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	containers := map[string]string{"oceanbase": "aiv-drill-oceanbase"}
	for _, comp := range components.All() {
		if comp.ID == "database" {
			continue
		}
		containers[comp.LegacyName] = "aiv-drill-" + comp.ID
	}
	if err := st.SaveMeta(state.DeployMeta{
		DatastoreBackend: "oceanbase",
		Namespace:        namespace,
		Containers:       containers,
	}); err != nil {
		t.Fatal(err)
	}
	if err := st.SaveVars(map[string]string{
		"OB_BACKEND":         "oceanbase",
		"OB_TENANT_PASSWORD": "private-secret-value",
		"FE_PORT":            "8080",
	}); err != nil {
		t.Fatal(err)
	}
	return bundleDir, workdir, namespace, cliTarget, targetIDs
}

type fakeDockerState struct {
	version       string
	db            containerSnapshot
	services      map[string]containerSnapshot // component ID -> snapshot
	images        map[string]string            // pinned ref -> image ID
	applyCount    int
	installCount  int
	installErr    error
	afterApplyMut func(f *fakeDockerState)
}

func newFakeDocker(targetIDs map[string]string, bundle *upgradeBundle) *fakeDockerState {
	services := map[string]containerSnapshot{}
	images := map[string]string{}
	for compID, pin := range bundle.ComponentPins {
		services[compID] = containerSnapshot{
			ID:        "old-" + compID,
			ImageID:   "sha256:old-" + compID,
			Running:   true,
			Health:    "healthy",
			StartedAt: "2026-12-30T00:00:00Z",
			Ports:     []string{"127.0.0.1:8080->80/tcp"},
			Volumes:   []string{"vol-" + compID + ":/data"},
		}
		images[pin] = targetIDs[compID]
	}
	return &fakeDockerState{
		version: "0.7.1",
		db: containerSnapshot{
			ID:        "db-1",
			ImageID:   "sha256:oceanbase-ce-fixed",
			Running:   true,
			Health:    "healthy",
			StartedAt: "2026-12-29T00:00:00Z",
			Volumes:   []string{"aiv-drill-ob:/root/ob"},
		},
		services: services,
		images:   images,
	}
}

func (f *fakeDockerState) deps(bundle *upgradeBundle) upgradeDeps {
	return upgradeDeps{
		now: func() time.Time { return time.Date(2027, 1, 1, 4, 0, 0, 0, time.UTC) },
		inspectContainer: func(_ context.Context, name string) (containerSnapshot, error) {
			if name == "aiv-drill-oceanbase" {
				return f.db, nil
			}
			compID := strings.TrimPrefix(name, "aiv-drill-")
			snap, ok := f.services[compID]
			if !ok {
				return containerSnapshot{}, fmt.Errorf("missing container %s", name)
			}
			return snap, nil
		},
		imageExists: func(_ context.Context, ref string) (string, error) {
			id, ok := f.images[ref]
			if !ok {
				return "", errors.New("image not found")
			}
			return id, nil
		},
		applyServices: func(_ context.Context, _ upgradeOptions, b *upgradeBundle, _ *state.State) error {
			f.applyCount++
			for compID, pin := range b.ComponentPins {
				s := f.services[compID]
				s.ImageID = f.images[pin]
				s.StartedAt = fmt.Sprintf("2027-01-01T04:00:%02dZ", f.applyCount)
				f.services[compID] = s
			}
			f.version = b.Version
			if f.afterApplyMut != nil {
				f.afterApplyMut(f)
			}
			return nil
		},
		readVersion: func(_ context.Context, _ string) (string, error) {
			return f.version, nil
		},
		verifyCLI: func(_ context.Context, _, _ string) error { return nil },
		installCLI: func(_ context.Context, b *upgradeBundle, target string) error {
			f.installCount++
			if f.installErr != nil {
				return f.installErr
			}
			return os.WriteFile(target, []byte("installed-"+b.Version), 0o755)
		},
		defaultCLITarget: func() (string, error) { return "", errors.New("unused") },
	}
}

func TestUpgradeDeploymentVersion(t *testing.T) {
	for _, tc := range []struct {
		name, body, want string
	}{
		{"reused backend", `{"code":0,"data":{"expected":{"product_version":"0.8.1"},"backend":{"product_version":"0.7.1"}}}`, "0.8.1"},
		{"daily", `{"code":0,"data":{"expected":{"product_version":"0.8.1-daily.20261230.2"}}}`, "0.8.1-daily.20261230.2"},
		{"missing manifest", `{"code":0,"data":{"expected":null,"backend":{"product_version":"0.7.1"}}}`, ""},
		{"unrelated version fields", `{"code":0,"version":"0.8.1","data":{"version":"0.8.1"}}`, ""},
		{"unknown release", `{"code":0,"data":{"expected":{"product_version":"unknown"}}}`, ""},
		{"API error", `{"code":1,"data":{"expected":{"product_version":"0.8.1"}}}`, ""},
		{"missing code", `{"data":{"expected":{"product_version":"0.8.1"}}}`, ""},
		{"invalid response", `{"code":0`, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			got, err := decodeDeploymentVersion(strings.NewReader(tc.body))
			if got != tc.want || (err != nil) != (tc.want == "") {
				t.Fatalf("got version %q, err %v, want %q", got, err, tc.want)
			}
		})
	}
}

func TestUpgradeSavedSettings(t *testing.T) {
	dir, workdir, ns, _, ids := makeUpgradeFixture(t, "0.8.1")
	bundle, err := loadAndVerifyUpgradeBundle(context.Background(), dir, "", func(context.Context, string, string) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	st := state.NewState(workdir, ns)
	for _, tc := range []struct {
		name           string
		vars           map[string]string
		endpoint, want string
	}{
		{"blueprint defaults", nil, "", "http://127.0.0.1:5174"},
		{"saved port", map[string]string{"FE_PORT": "5184", "PUBLIC_HOST": "demo.invalid"}, "", "http://demo.invalid:5184"},
		{"role alias wins", map[string]string{"FE_PORT": "5184", "FRONTEND_PORT": "9100"}, "", "http://127.0.0.1:9100"},
		{"explicit endpoint", map[string]string{"FE_PORT": "5184"}, "https://demo.invalid", "https://demo.invalid"},
		{"external database", map[string]string{"OB_MANAGED": "false"}, "", ""},
		{"external database alias", map[string]string{"DATABASE_MANAGED": "false"}, "", ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if err := st.SaveVars(tc.vars); err != nil {
				t.Fatal(err)
			}
			deps := newFakeDocker(ids, bundle).deps(bundle)
			deps.readVersion = func(_ context.Context, endpoint string) (string, error) {
				if tc.want == "" || endpoint != tc.want {
					t.Fatalf("unexpected version request to %q, want %q", endpoint, tc.want)
				}
				return "0.7.1", nil
			}
			opts := upgradeOptions{FromDir: dir, Workdir: workdir, Namespace: ns, Endpoint: tc.endpoint, DryRun: true}
			_, err := runUpgrade(context.Background(), opts, deps)
			if tc.want == "" {
				if err == nil || !strings.Contains(err.Error(), "external unmanaged") {
					t.Fatalf("expected external deployment rejection, got %v", err)
				}
			} else if err != nil {
				t.Fatal(err)
			}
		})
	}
}

func TestUpgradeDryRunAndValidationRejectBeforeDowntime(t *testing.T) {
	bundleDir, workdir, ns, cliTarget, targetIDs := makeUpgradeFixture(t, "0.8.1")
	bundle, err := loadAndVerifyUpgradeBundle(context.Background(), bundleDir, "", func(context.Context, string, string) error { return nil })
	if err != nil {
		t.Fatalf("load bundle: %v", err)
	}
	fake := newFakeDocker(targetIDs, bundle)
	opts := upgradeOptions{FromDir: bundleDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget, DryRun: true}

	report, err := runUpgrade(context.Background(), opts, fake.deps(bundle))
	if err != nil {
		t.Fatalf("dry-run failed: %v", err)
	}
	if !report.DryRun || report.Changed || report.CurrentVersion != "0.7.1" || report.TargetVersion != "0.8.1" {
		t.Fatalf("unexpected dry-run report: %+v", report)
	}
	if fake.applyCount != 0 || fake.installCount != 0 {
		t.Fatalf("dry-run mutated deployment: apply=%d install=%d", fake.applyCount, fake.installCount)
	}
	if _, err := os.Stat(filepath.Join(workdir, ns, "state", upgradeStateFileName)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("dry-run wrote upgrade-state.json")
	}

	// Missing local image rejected before downtime
	var anyPin string
	for _, pin := range bundle.ComponentPins {
		anyPin = pin
		break
	}
	delete(fake.images, anyPin)
	if _, err := runUpgrade(context.Background(), upgradeOptions{FromDir: bundleDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget}, fake.deps(bundle)); err == nil || !strings.Contains(err.Error(), "missing locally") {
		t.Fatalf("expected missing image rejection, got %v", err)
	}
	if fake.applyCount != 0 {
		t.Fatalf("applyServices ran despite missing image")
	}

	// Corrupted checksum rejected before downtime
	if err := os.WriteFile(filepath.Join(bundleDir, "upgrade.vars.yaml"), []byte("corrupted: true\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := runUpgrade(context.Background(), opts, fake.deps(bundle)); err == nil || !strings.Contains(err.Error(), "SHA-256") && !strings.Contains(err.Error(), "does not match") {
		t.Fatalf("expected checksum/manifest rejection, got %v", err)
	}
}

func TestUpgradeRejectsDowngradeAndUnsupportedBackends(t *testing.T) {
	bundleDir, workdir, ns, cliTarget, targetIDs := makeUpgradeFixture(t, "0.7.0")
	bundle, err := loadAndVerifyUpgradeBundle(context.Background(), bundleDir, "", func(context.Context, string, string) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	fake := newFakeDocker(targetIDs, bundle)
	fake.version = "0.7.1"
	if _, err := runUpgrade(context.Background(), upgradeOptions{FromDir: bundleDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget}, fake.deps(bundle)); err == nil || !strings.Contains(err.Error(), "downgrade") {
		t.Fatalf("expected downgrade refusal, got %v", err)
	}
	st := state.NewState(workdir, ns)
	meta, _ := st.LoadMeta()
	meta.DatastoreBackend = "seekdb"
	_ = st.SaveMeta(*meta)
	if _, err := runUpgrade(context.Background(), upgradeOptions{FromDir: bundleDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget}, fake.deps(bundle)); err == nil || !strings.Contains(err.Error(), "OceanBase CE") {
		t.Fatalf("expected seekdb rejection, got %v", err)
	}
}

func TestUpgradeCLIFailureRetryPreservesAllFiveServiceStartTimes(t *testing.T) {
	bundleDir, workdir, ns, cliTarget, targetIDs := makeUpgradeFixture(t, "0.8.1")
	bundle, err := loadAndVerifyUpgradeBundle(context.Background(), bundleDir, "", func(context.Context, string, string) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	fake := newFakeDocker(targetIDs, bundle)
	fake.installErr = errors.New("permission denied on host binary")

	opts := upgradeOptions{FromDir: bundleDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget}
	report, err := runUpgrade(context.Background(), opts, fake.deps(bundle))
	if err == nil || !strings.Contains(err.Error(), "services were NOT restarted") {
		t.Fatalf("expected CLI replacement failure, got report=%+v err=%v", report, err)
	}
	if fake.applyCount != 1 || fake.installCount != 1 {
		t.Fatalf("unexpected counts after first run: apply=%d install=%d", fake.applyCount, fake.installCount)
	}
	startTimesBeforeRetry := snapshotStartTimes(fake.services)
	st := state.NewState(workdir, ns)
	rec, err := loadUpgradeState(st)
	if err != nil || rec.Stage != upgradeStageCLIReplace {
		t.Fatalf("expected stage cli_replace, got %+v err=%v", rec, err)
	}
	savedVars, err := st.LoadVars()
	if err != nil || savedVars["OB_TENANT_PASSWORD"] != "private-secret-value" || savedVars["FE_PORT"] != "8080" {
		t.Fatalf("private vars were not preserved: %+v err=%v", savedVars, err)
	}

	// Dry-run while pending cli_replace must stay read-only and report pending retry.
	dryReport, err := runUpgrade(context.Background(), upgradeOptions{FromDir: bundleDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget, DryRun: true}, fake.deps(bundle))
	if err != nil || dryReport.ResumedStage != upgradeStageCLIReplace || dryReport.CLIOutcome != "pending-retry" {
		t.Fatalf("unexpected resume dry-run: %+v err=%v", dryReport, err)
	}
	if fake.applyCount != 1 || fake.installCount != 1 {
		t.Fatalf("resume dry-run mutated state")
	}

	// Conflicting target version must be refused before mutation.
	otherDir, _, _, _, _ := makeUpgradeFixture(t, "0.8.2")
	conflictDeps := fake.deps(bundle)
	conflictDeps.imageExists = func(context.Context, string) (string, error) {
		t.Fatal("conflicting target should be rejected before inspecting its images")
		return "", nil
	}
	if _, err := runUpgrade(context.Background(), upgradeOptions{FromDir: otherDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget}, conflictDeps); err == nil || !strings.Contains(err.Error(), "incomplete upgrade") {
		t.Fatalf("expected conflicting target refusal, got %v", err)
	}

	// Retry after fixing CLI permissions: MUST skip service apply and keep all 5 start times identical.
	fake.installErr = nil
	finalReport, err := runUpgrade(context.Background(), opts, fake.deps(bundle))
	if err != nil {
		t.Fatalf("retry failed: %v", err)
	}
	if fake.applyCount != 1 {
		t.Fatalf("retry restarted services! applyCount=%d want=1", fake.applyCount)
	}
	if fake.installCount != 2 {
		t.Fatalf("expected retry to call installCLI once more, got %d", fake.installCount)
	}
	for compID, wantStart := range startTimesBeforeRetry {
		if gotStart := fake.services[compID].StartedAt; gotStart != wantStart {
			t.Fatalf("service %s start time changed across CLI retry: got %s want %s", compID, gotStart, wantStart)
		}
	}
	cliData, err := os.ReadFile(cliTarget)
	if err != nil || string(cliData) != "installed-0.8.1" {
		t.Fatalf("CLI binary not replaced: %q err=%v", string(cliData), err)
	}
	if finalReport.ResumedStage != upgradeStageCLIReplace {
		t.Fatalf("expected resumedStage=cli_replace, got %+v", finalReport)
	}
	rec, err = loadUpgradeState(st)
	if err != nil || rec.Stage != upgradeStageCompleted {
		t.Fatalf("expected completed stage, got %+v err=%v", rec, err)
	}
}

func TestUpgradeDetectsDBMutationAndDriftAtCLIReplace(t *testing.T) {
	bundleDir, workdir, ns, cliTarget, targetIDs := makeUpgradeFixture(t, "0.8.1")
	bundle, err := loadAndVerifyUpgradeBundle(context.Background(), bundleDir, "", func(context.Context, string, string) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	fake := newFakeDocker(targetIDs, bundle)
	fake.afterApplyMut = func(f *fakeDockerState) {
		f.db.ImageID = "sha256:database-mutated"
	}
	if _, err := runUpgrade(context.Background(), upgradeOptions{FromDir: bundleDir, Workdir: workdir, Namespace: ns, CLITarget: cliTarget}, fake.deps(bundle)); err == nil || !strings.Contains(err.Error(), "database image ID or volumes changed") {
		t.Fatalf("expected database mutation refusal, got %v", err)
	}
	if fake.installCount != 0 {
		t.Fatalf("CLI should not be replaced when DB verification fails")
	}

	// Drift check during cli_replace resume
	bundleDir2, workdir2, ns2, cliTarget2, targetIDs2 := makeUpgradeFixture(t, "0.8.1")
	bundle2, err := loadAndVerifyUpgradeBundle(context.Background(), bundleDir2, "", func(context.Context, string, string) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	fake2 := newFakeDocker(targetIDs2, bundle2)
	fake2.installErr = errors.New("cli locked")
	_, _ = runUpgrade(context.Background(), upgradeOptions{FromDir: bundleDir2, Workdir: workdir2, Namespace: ns2, CLITarget: cliTarget2}, fake2.deps(bundle2))
	fake2.installErr = nil
	fake2.db.Volumes = []string{"other-volume:/root/ob"}
	if _, err := runUpgrade(context.Background(), upgradeOptions{FromDir: bundleDir2, Workdir: workdir2, Namespace: ns2, CLITarget: cliTarget2}, fake2.deps(bundle2)); err == nil || !strings.Contains(err.Error(), "drifted") {
		t.Fatalf("expected drift refusal, got %v", err)
	}
}
