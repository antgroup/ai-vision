package runtime

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/diagnosis"
)

// Docker runs against a throwaway executable. Any unexpected side effect in
// these read-only paths becomes part of the failure, even on a Docker host.
func diagnosisTestApp(t *testing.T, script string) *App {
	t.Helper()
	path := filepath.Join(t.TempDir(), "docker")
	if err := os.WriteFile(path, []byte("#!/bin/sh\nset -eu\n"+script), 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("DOCKER_BIN", path)
	a, err := datastoreApp(t, "aivision.yaml", map[string]string{"OB_BACKEND": "seekdb"})
	if err != nil {
		t.Fatal(err)
	}
	if err = a.State.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	return a
}

func TestDiagnosisBlockedBeforeUpgradeAndPurge(t *testing.T) {
	log := filepath.Join(t.TempDir(), "mutations")
	t.Setenv("MUTATIONS", log)
	a := diagnosisTestApp(t, `
case "$1 $2" in
  'container inspect') echo '[{"Id":"installed","Config":{"Labels":{}}}]' ;;
  'volume inspect') echo '[{"Name":"'"$3"'","Labels":{}}]' ;;
  'exec signoz-ob') echo '{"state":"legacy"}' ;;
  *) echo "$1" >>"$MUTATIONS"; exit 1 ;;
esac
`)
	for _, run := range []func() error{a.Gauge, a.Deploy, func() error { return a.Cast(false, false) }, func() error { return a.Redeploy(false, false) }} {
		if err := run(); err == nil || !strings.Contains(err.Error(), "migration required") || !strings.Contains(err.Error(), "migrate diagnosis-storage --dry-run") {
			t.Fatalf("legacy deployment was not blocked with an upgrade path: %v", err)
		}
	}
	if _, err := os.Stat(log); !os.IsNotExist(err) {
		t.Fatal("preflight changed the deployment")
	}
	if _, err := os.Stat(filepath.Join(a.State.StateDir, "secrets")); !os.IsNotExist(err) {
		t.Fatal("provisioned before approval")
	}
	r := testMigrationRun(a)
	if err := a.checkpoint(r, frozen); err != nil {
		t.Fatal(err)
	}
	if err := a.Destroy(DestroyOpts{Purge: true}); err == nil || !strings.Contains(err.Error(), "--resume") {
		t.Fatalf("purge was not blocked: %v", err)
	}
}

func testMigrationRun(a *App) *migrationRun {
	r := &migrationRun{ID: strings.Repeat("1", 32), Plan: strings.Repeat("2", 64), Target: a.migrationTarget(),
		Previous: DeployMeta{Namespace: a.State.Namespace}, PreviousVars: map[string]string{"SECRET_KEY": "previous-private-value"}}
	r.Images = map[string]string{}
	r.Containers = map[string]string{}
	for _, name := range append([]string{databaseName}, appNames...) {
		r.Images[name] = "sha256:" + fingerprint(name)
		r.Containers[name] = fingerprint(name)
	}
	r.BackupSHA = fingerprint("backup")
	r.Installation = strings.Repeat("3", 32)
	return r
}

func TestDiagnosisJournalDurabilityAndRecovery(t *testing.T) {
	a := diagnosisTestApp(t, "exit 1")
	r := testMigrationRun(a)
	for _, phase := range []string{accepted, frozen, backedUp, applying, migrated, opening, complete, restored} {
		if err := a.checkpoint(r, phase); err != nil {
			t.Fatal(err)
		}
		info, err := os.Stat(a.migrationPath())
		if err != nil || info.Mode().Perm() != 0600 {
			t.Fatal("journal must remain private")
		}
		got, err := a.readMigration()
		if err != nil || got.ID != r.ID || got.Phase != phase || got.Target != r.Target || got.PreviousVars["SECRET_KEY"] != "previous-private-value" {
			t.Fatalf("lost checkpoint at %s: %v", phase, err)
		}
		if (a.guardDiagnosisJournal() != nil) != (phase != complete && phase != restored) {
			t.Errorf("bad recovery gate at %s", phase)
		}
	}
	r.Reverting = true
	if err := a.checkpoint(r, complete); err != nil {
		t.Fatal(err)
	}
	if err := a.guardDiagnosisJournal(); err == nil || !strings.Contains(err.Error(), "--rollback") {
		t.Fatalf("expected interrupted rollback: %v", err)
	}
	r.Failure = "exposed-credential"
	if err := a.checkpoint(r, complete); err != nil {
		t.Fatal(err)
	}
	if err := a.showDiagnosisMigration(); err == nil || strings.Contains(err.Error(), r.Failure) {
		t.Fatal("trusted an unrecognized failure reason")
	}
	r.Failure = r.failureStage()
	if err := a.checkpoint(r, complete); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(a.migrationPath(), 0644); err != nil {
		t.Fatal(err)
	}
	if err := a.guardDiagnosisJournal(); err == nil {
		t.Fatal("used an exposed recovery journal")
	}
	if err := os.Chmod(a.migrationPath(), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(a.migrationPath(), []byte("{"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := a.guardDiagnosisJournal(); err == nil {
		t.Fatal("a corrupt journal looked like a fresh deployment")
	}
}

func prepareRollbackContainers(t *testing.T, a *App, dir string, live, reconciled bool) *migrationRun {
	t.Helper()
	// The Docker fixture has no service endpoints.
	for i := range a.BP.Components {
		a.BP.Components[i].Health = &Health{}
	}
	r := testMigrationRun(a)
	r.Previous.Containers = map[string]string{}
	write := func(key string, c migrationContainer) {
		t.Helper()
		raw, err := json.Marshal([]migrationContainer{c})
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, key), raw, 0600); err != nil {
			t.Fatal(err)
		}
	}
	for _, role := range append([]string{databaseName}, appNames...) {
		name := a.ContainerName(*a.BP.Component(role))
		c, err := a.inspectMigrationContainer(name)
		if err != nil {
			t.Fatal(err)
		}
		r.Previous.Containers[role] = name
		r.Containers[role], r.Images[role] = c.ID, c.Image
		if role == databaseName || (reconciled && role == dataBackend) {
			write(c.ID, c)
			continue
		}
		old := c
		old.Name = "/" + r.parked(role)
		old.State = containerLifecycleState{Status: "exited"}
		write(old.ID, old)
		if live {
			c.ID = fingerprint("new-" + name)
			c.Config.Labels[migrationLabel] = r.ID
			write(name, c)
		} else if err := os.Remove(filepath.Join(dir, name)); err != nil {
			t.Fatal(err)
		}
	}
	data := []byte("snapshot")
	r.BackupSHA = fmt.Sprintf("%x", sha256.Sum256(data))
	if err := os.WriteFile(a.snapshotPath(r), data, 0600); err != nil {
		t.Fatal(err)
	}
	return r
}

func TestDiagnosisTraceKeyConflictPreflight(t *testing.T) {
	for _, tc := range []struct {
		name, state, action string
		opts                DiagnosisMigrationOptions
	}{
		{"guided upgrade", "legacy", "Upgrade", DiagnosisMigrationOptions{guided: true}},
		{"upgrade dry run", "legacy", "Upgrade", DiagnosisMigrationOptions{DryRun: true}},
		{"rollback dry run", "ready", "Rollback", DiagnosisMigrationOptions{DryRun: true}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a, dir := diagnosisInventoryApp(t)
			output, err := os.CreateTemp(dir, "preflight")
			if err != nil {
				t.Fatal(err)
			}
			defer output.Close()
			stdout := os.Stdout
			os.Stdout = output
			a.Log = NewLogger(false)
			os.Stdout = stdout

			id := strings.Repeat("a", 32)
			t.Setenv("PROBE", `{"state":"ready","installation_id":"`+id+`"}`)
			t.Setenv("SCAN", fmt.Sprintf(`{"state":%q,"installation_id":%q,"plan":%q,"blocked":1,"counts":{"trace_key_conflicts":1}}`, tc.state, id, fingerprint("plan")))
			input := strings.NewReader("y\n")
			err = a.MigrateDiagnosisStorage(tc.opts, input)
			if (err != nil) != (tc.state == "legacy") || input.Len() != 2 {
				t.Fatalf("unexpected preflight result: %v, input remaining=%d", err, input.Len())
			}
			data, err := os.ReadFile(output.Name())
			if err != nil {
				t.Fatal(err)
			}
			log := string(data)
			if !strings.Contains(log, tc.action+" blocked") || !strings.Contains(log, "trace_key_conflict entries") ||
				!strings.Contains(log, "--dry-run --report FILE") || strings.Contains(log, "confirmation code:") {
				t.Fatalf("expected conflict guidance without approval: %s", log)
			}
		})
	}
}

func TestDiagnosisRollbackPreflightIncludesLiveEvidence(t *testing.T) {
	for _, tc := range []struct {
		name, phase                          string
		reverting, live, reconciled, refusal bool
	}{
		{name: "first rollback", phase: complete, live: true},
		{name: "retry before stopping services", phase: complete, reverting: true, live: true},
		{name: "traffic open before final checkpoint", phase: opening, live: true},
		{name: "locked check blocked after shutdown", phase: complete, reverting: true, refusal: true},
		{name: "retry after removing staged services", phase: complete, reverting: true},
		{name: "original provider already restored", phase: complete, reverting: true, reconciled: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			a, dir := diagnosisInventoryApp(t)
			r := prepareRollbackContainers(t, a, dir, tc.live, tc.reconciled)
			r.Reverting, r.Reconciled = tc.reverting, tc.reconciled
			if err := a.checkpoint(r, tc.phase); err != nil {
				t.Fatal(err)
			}
			identity := fmt.Sprintf(`"run_id":%q,"plan":%q,"installation_id":%q`, r.ID, r.Plan, r.Installation)
			t.Setenv("SCAN", `{"state":"ready","stage":"done",`+identity+`,"blocked":6,"counts":{"withdrawn":1,"unverified_links":2,"running_tasks":1,"destination_conflicts":1,"trace_key_conflicts":1}}`)
			t.Setenv("RECOVERY_DB", a.Vars["OB_CONTAINER"])
			t.Setenv("DB_STATE", `{"ID":"`+r.Containers[databaseName]+`","State":{"Running":true}}`)
			t.Setenv("REVERTED", `{"state":"legacy","stage":"reverted",`+identity+`}`)
			t.Setenv("REFUSAL", "")
			t.Setenv("RECOVERY_PROBE", `{"state":"interrupted","stage":"reversing",`+identity+`}`)
			if tc.reconciled {
				t.Setenv("RECOVERY_PROBE", os.Getenv("REVERTED"))
			} else if tc.refusal {
				t.Setenv("RECOVERY_PROBE", `{"state":"ready","stage":"done",`+identity+`}`)
				t.Setenv("REFUSAL", os.Getenv("SCAN"))
			}
			code := fingerprint([]any{"rollback", r.ID, r.Target, r.Plan, r.Images, r.Containers, r.Phase, r.Installation})[:20]
			input := strings.NewReader(code + "\n")
			err := a.MigrateDiagnosisStorage(DiagnosisMigrationOptions{Rollback: true}, input)
			blocked := tc.live || tc.refusal
			if blocked {
				for _, want := range []string{"withdrawn=1", "unverified_links=2", "running_tasks=1", "destination_conflicts=1", "trace_key_conflicts=1", "verify ownership"} {
					if err == nil || !strings.Contains(err.Error(), want) {
						t.Fatalf("expected %s, got %v", want, err)
					}
				}
				if (input.Len() != 0) != tc.live {
					t.Fatalf("unexpected confirmation for live=%t", tc.live)
				}
			} else if err != nil {
				t.Fatalf("failed to resume recovery: %v", err)
			}
			journal, err := a.readMigration()
			if err != nil || journal == nil {
				t.Fatalf("missing rollback journal: %v", err)
			}
			if (blocked && (journal.Phase != tc.phase || journal.Reverting != tc.reverting)) || (!blocked && journal.Phase != restored) {
				t.Fatalf("unexpected state after rollback: %s reverting=%t", journal.Phase, journal.Reverting)
			}
			if _, err := os.Stat(filepath.Join(dir, "scans")); (err == nil) != tc.live {
				t.Fatalf("unexpected managed scan for live=%t: %v", tc.live, err)
			}
			if _, err := os.Stat(filepath.Join(dir, "restores")); (err == nil) == blocked {
				t.Fatalf("unexpected restore commands for blocked=%t: %v", blocked, err)
			}
			if _, err := os.Stat(filepath.Join(dir, "unexpected")); !os.IsNotExist(err) {
				t.Fatal("unexpected Docker action")
			}
		})
	}
}

func TestDiagnosisResumeBindsApprovalAndSnapshot(t *testing.T) {
	a := diagnosisTestApp(t, "exit 1")
	r := testMigrationRun(a)
	r.Installation = strings.Repeat("3", 32)
	report := diagnosis.Report{State: "ready", RunID: r.ID, Plan: r.Plan, InstallationID: r.Installation, Stage: "done"}
	if !r.matchesReady(report) {
		t.Fatal("verified state rejected")
	}
	report.State, report.Stage = "legacy", "reverted"
	if !r.matchesReverted(report) {
		t.Fatal("verified rollback rejected")
	}
	for _, change := range []func(*diagnosis.Report){
		func(v *diagnosis.Report) { v.RunID = "" },
		func(v *diagnosis.Report) { v.Plan = strings.Repeat("e", 64) },
		func(v *diagnosis.Report) { v.InstallationID = strings.Repeat("f", 32) },
	} {
		altered := report
		change(&altered)
		if r.matchesReverted(altered) {
			t.Fatal("rollback accepted an unrelated destination")
		}
		altered.State, altered.Stage = "ready", "done"
		if r.matchesReady(altered) {
			t.Fatal("resume accepted an unrelated destination")
		}
	}
	a.Vars["BE_IMAGE"] = "new-image"
	if a.migrationTarget() == r.Target {
		t.Fatal("approval survived a release change")
	}
	data := []byte("old snapshot")
	r.BackupSHA = fmt.Sprintf("%x", sha256.Sum256(data))
	if err := os.WriteFile(a.snapshotPath(r), data, 0600); err != nil {
		t.Fatal(err)
	}
	if err := a.verifySnapshot(r); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(a.snapshotPath(r), []byte("changed"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := a.verifySnapshot(r); err == nil {
		t.Fatal("used corrupted rollback material")
	}
}

func TestDiagnosisReportIsPrivateAndExclusive(t *testing.T) {
	a := diagnosisTestApp(t, `
umask 077
test -n "$OCEANBASE_DSN"
case "$*" in *"$OCEANBASE_DSN"*) exit 2;; esac
for arg; do
    case "$arg" in
        type=bind,source=*) d=${arg#type=bind,source=};d=${d%,target=/report}; echo '{"trace_id":"fixture"}' > "$d/manifest.jsonl";;
    esac
done
echo "$SCAN"
`)
	for _, scan := range []string{
		`{"state":"legacy","counts":{"business_traces":1}}`,
		`{"state":"ready","installation_id":"11111111111111111111111111111111","blocked":1,"counts":{"destination_conflicts":1}}`,
	} {
		t.Setenv("SCAN", scan)
		report := filepath.Join(t.TempDir(), "report.jsonl")
		if _, err := a.scanStorage("image", report); err != nil {
			t.Fatal(err)
		}
		st, err := os.Stat(report)
		if err != nil || st.Mode().Perm() != 0600 {
			t.Fatalf("missing or unprotected report for %s: %v", scan, err)
		}
		if _, err := a.scanStorage("image", report); err == nil {
			t.Fatal("replaced a previous inventory")
		}
		if data, err := os.ReadFile(report); err != nil || strings.TrimSpace(string(data)) != `{"trace_id":"fixture"}` {
			t.Fatalf("provider manifest missing or changed: %v", err)
		}
	}
}

func TestDiagnosisRequiresSpaceForBackupAndDatabase(t *testing.T) {
	for _, tc := range []struct {
		name            string
		state, database int64
		success         bool
	}{
		{"backup too large", 999, 999999, false},
		{"possible shared filesystem", 1004, 999999, false},
		{"additional rows do not fit", 999999, 4, false},
		{"both locations fit", 1005, 5, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			err := validateCapacity(1000, 4097, tc.state, tc.database)
			if (err == nil) != tc.success {
				t.Fatalf("unexpected capacity result %v", err)
			}
		})
	}
}

func TestDiagnosisMaintenanceExposesNoHostPort(t *testing.T) {
	a := diagnosisTestApp(t, "exit 1")
	a.migrationID = strings.Repeat("a", 32)
	for _, role := range []string{"be", "agentlens"} {
		c := *a.BP.Component(role)
		c.Env["AIVISION_DIAGNOSIS_MAINTENANCE"] = "true"
		h := a.componentHealth(c, a.ComponentVars(c))
		if h.HTTP != "" || !strings.Contains(strings.Join(h.ExecArgv, " "), "--network container:"+a.ContainerName(c)) {
			t.Errorf("maintenance probe must use %s network namespace", role)
		}
	}
}

func TestDiagnosisPreservesSigningTokenAndDeletionEpoch(t *testing.T) {
	var old migrationContainer
	old.Config.Env = []string{"AGENTLENS_TOKEN=installed-signing-key", "AIVISION_TRACE_DELETION_EPOCH=installed-epoch"}
	for _, role := range []string{"be", "agentlens", dataBackend, "antcollector-gw"} {
		target := map[string]string{"AIVISION_TRACE_DELETION_EPOCH": "installed-epoch"}
		if role == "be" || role == "agentlens" {
			target["AGENTLENS_TOKEN"] = "installed-signing-key"
		}
		if err := old.validateContinuity(role, target); err != nil {
			t.Fatal(err)
		}
		for k, v := range target {
			target[k] = "new-private-value"
			err := old.validateContinuity(role, target)
			if err == nil || strings.Contains(err.Error(), v) || strings.Contains(err.Error(), target[k]) {
				t.Fatalf("%s must block a change to %s without revealing values", role, k)
			}
			target[k] = v
		}
	}
}

func TestDiagnosisPurgeVerifiesRetainedOwnership(t *testing.T) {
	a := diagnosisTestApp(t, `
case "$3" in
 *-agentlens)
  echo '[{"Id":"'"$TEST_ID"'","Name":"/'"$3"'","Config":{"Labels":{"aivision.forge.namespace":"'"$TEST_NS"'","aivision.forge.component":"agentlens"}},"State":{"Status":"exited"}}]'
  ;;
 *) echo "No such container: $3" >&2; exit 1;;
esac
`)
	r := testMigrationRun(a)
	t.Setenv("TEST_NS", a.State.Namespace)
	t.Setenv("TEST_ID", r.Containers["agentlens"])
	if err := a.checkpoint(r, complete); err != nil {
		t.Fatal(err)
	}
	if ids, err := a.retainedToPurge(); err != nil || len(ids) != 1 || ids[0] != r.Containers["agentlens"] {
		t.Fatalf("expected only matching retained container, got %v %v", ids, err)
	}
	t.Setenv("TEST_ID", fingerprint("other-container"))
	if _, err := a.retainedToPurge(); err == nil {
		t.Fatal("purge accepted replacement container")
	}
	if err := a.checkpoint(r, restored); err != nil {
		t.Fatal(err)
	}
	if ids, err := a.retainedToPurge(); err != nil || len(ids) != 0 {
		t.Fatal("touched unrelated container after rollback")
	}
}
