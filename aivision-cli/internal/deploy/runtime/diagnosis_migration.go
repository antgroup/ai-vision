package runtime

import (
	"bufio"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/diagnosis"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

type DiagnosisMigrationOptions struct {
	DryRun, Resume, Rollback bool
	Confirm, Report          string
	guided                   bool
}

// Phases name durable completed work, except applying and opening which
// intentionally precede operations that the CLI cannot atomically observe.
const (
	accepted = "accepted"
	frozen   = "frozen"
	backedUp = "backed-up"
	applying = "applying"
	migrated = "migrated"
	opening  = "opening"
	complete = "complete"
	restored = "restored"
)

var appNames = []string{"signoz-ob", "antcollector-gw", "be", "agentlens", "fe"}

type migrationRun struct {
	ID, Phase, Target, Plan, Installation, BackupSHA, Failure string
	RequiredBytes                                             int64
	Images, Containers                                        map[string]string
	Previous                                                  DeployMeta
	PreviousVars                                              map[string]string
	Reverting, Reconciled                                     bool
}

func (r *migrationRun) failureStage() string {
	if r.Reverting {
		return "recovery"
	}
	return map[string]string{
		accepted: "service shutdown", frozen: "cold backup", backedUp: "frozen inventory",
		applying: "storage migration", migrated: "readiness verification", opening: "traffic activation",
	}[r.Phase]
}

func (r *migrationRun) pending() bool {
	return r != nil && r.Phase != restored && (r.Phase != complete || r.Reverting)
}

func (r *migrationRun) next() string {
	if r.Reverting {
		return "--rollback"
	}
	if r.Phase == complete {
		return "none"
	}
	return "--resume"
}

func (a *App) migrationPath() string {
	return filepath.Join(a.State.StateDir, "diagnosis-migration.json")
}

func (a *App) readMigration() (*migrationRun, error) {
	p := a.migrationPath()
	st, err := os.Lstat(p)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil || !st.Mode().IsRegular() || st.Mode().Perm()&0077 != 0 {
		return nil, errors.New("cannot verify private diagnosis migration state")
	}
	data, err := os.ReadFile(p)
	var r migrationRun
	if err != nil || json.Unmarshal(data, &r) != nil || !diagnosis.ID.MatchString(r.ID) || !diagnosis.Plan.MatchString(r.Plan) ||
		!diagnosis.Plan.MatchString(r.Target) || r.Previous.Namespace != a.State.Namespace ||
		(r.Installation != "" && !diagnosis.ID.MatchString(r.Installation)) || (r.BackupSHA != "" && !diagnosis.Plan.MatchString(r.BackupSHA)) ||
		(slices.Contains([]string{backedUp, applying, migrated, opening, complete}, r.Phase) && r.BackupSHA == "") ||
		(slices.Contains([]string{migrated, opening, complete}, r.Phase) && r.Installation == "") ||
		r.RequiredBytes < 0 || (r.Failure != "" && r.Failure != r.failureStage()) ||
		!slices.Contains([]string{accepted, frozen, backedUp, applying, migrated, opening, complete, restored}, r.Phase) {
		return nil, errors.New("invalid diagnosis migration journal; restore the matching private state")
	}
	for _, role := range append([]string{databaseName}, appNames...) {
		if !dockerID.MatchString(r.Containers[role]) || !strings.HasPrefix(r.Images[role], "sha256:") || !dockerID.MatchString(strings.TrimPrefix(r.Images[role], "sha256:")) {
			return nil, errors.New("incomplete diagnosis migration container identity")
		}
	}
	return &r, nil
}

func (a *App) checkpoint(r *migrationRun, phase string) error {
	// Publish the in-memory step only after its durable checkpoint.
	next := *r
	next.Phase = phase
	f, err := os.CreateTemp(a.State.StateDir, ".diagnosis-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	err = json.NewEncoder(f).Encode(next)
	if err = errors.Join(err, f.Sync(), f.Close()); err != nil {
		return err
	}
	if err = os.Rename(f.Name(), a.migrationPath()); err != nil {
		return err
	}
	dir, err := os.Open(a.State.StateDir)
	if err != nil {
		return err
	}
	defer dir.Close()
	if err = dir.Sync(); err != nil {
		return err
	}
	r.Phase = phase
	if r.Reverting && phase != restored {
		a.Log.Info("diagnosis migration %s: reverting from %s", r.ID, phase)
	} else {
		a.Log.Info("diagnosis migration %s: %s", r.ID, phase)
	}
	return nil
}

func (a *App) guardDiagnosisJournal() error {
	r, err := a.readMigration()
	if err != nil {
		return err
	}
	if r.pending() {
		return fmt.Errorf("diagnosis migration interrupted at %s; use aiv migrate diagnosis-storage %s with the same selectors", r.Phase, r.next())
	}
	return nil
}

func (a *App) showDiagnosisMigration() error {
	r, err := a.readMigration()
	if err != nil || r == nil {
		return err
	}
	if r.pending() {
		a.Log.Warn("diagnosis storage: %s, run=%s, maintenance incomplete; keep producers paused. Next: aiv migrate diagnosis-storage %s", r.Phase, r.ID, r.next())
		if r.Failure != "" {
			a.Log.Warn("stopped during %s", r.Failure)
		}
		if r.Target == a.migrationTarget() {
			if db, err := a.inspectMigrationContainer(r.Containers[databaseName]); err == nil && db.State.Running && db.ID == r.Containers[databaseName] {
				if report, err := a.runStorageTool(r.Images[dataBackend], "probe", "", ""); err == nil && report.RunID == r.ID {
					a.Log.Info("provider stage=%s completed=%d", report.Stage, report.Completed)
				}
			}
		}
	} else {
		a.Log.Info("diagnosis storage migration: %s, run=%s", r.Phase, r.ID)
	}
	return nil
}

func fingerprint(v any) string {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	} // only JSON-compatible configuration and scalar values
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

func (a *App) migrationTarget() string {
	// A generated credential is provisioned only after confirmation. Explicit
	// credentials and every other resolved setting must remain unchanged.
	cfg := maps.Clone(a.Vars)
	if a.BP.Config.Vars[storageKeyEnv] == "" {
		delete(cfg, storageKeyEnv)
	}
	delete(cfg, "ORG_ID")
	return fingerprint([]any{a.BP.Metadata, a.BP.Components, cfg})
}

func (a *App) confirmMigration(opts DiagnosisMigrationOptions, in io.Reader, r *migrationRun, action string) error {
	if opts.guided {
		a.Log.Warn("AI Vision will stop services, take a cold backup, migrate and verify the data, then start the selected release.")
		a.Log.Warn("Pause producers, scheduling and external writers. Drain tasks and queues and check your recovery plan before continuing.")
		a.Log.Info("Back up and upgrade now? [y/N]")
		line, err := bufio.NewReader(io.LimitReader(in, 128)).ReadString('\n')
		answer := strings.TrimSpace(line)
		if err != nil || (!strings.EqualFold(answer, "y") && !strings.EqualFold(answer, "yes")) {
			return errors.New("upgrade cancelled; existing services and data are unchanged")
		}
		return a.Ctx.Err()
	}
	code := fingerprint([]any{action, r.ID, r.Target, r.Plan, r.Images, r.Containers, r.Phase, r.Installation})[:20]
	a.Log.Info("operation=%s namespace=%s workdir=%s database=%s/signoz data-backend=%s",
		action, a.State.Namespace, a.State.Workdir, a.Vars["OB_BACKEND"], r.Images["signoz-ob"])
	a.Log.Warn("Pause producers, scheduling and external writers. Drain tasks and queues. Confirm that you have rehearsed restoration before continuing.")
	a.Log.Info("confirmation code: %s", code)
	if opts.DryRun {
		return nil
	}
	reply := opts.Confirm
	if reply == "" {
		a.Log.Info("Type this code to confirm the maintenance window. Any other input cancels.")
		line, err := bufio.NewReader(io.LimitReader(in, 128)).ReadString('\n')
		if err == nil {
			reply = strings.TrimSpace(line)
		}
	}
	if reply != code {
		return fmt.Errorf("diagnosis migration cancelled or plan changed; no new changes made")
	}
	return nil
}

func (a *App) savedLegacyStorage() bool {
	return a.Vars[storageModeEnv] == "legacy" && a.VarSources[storageModeEnv] == "saved"
}

// GuideDiagnosisUpgrade is called only for an interactive cast or redeploy.
// Explicit migrate, resume and rollback always retain plan-bound confirmation.
func (a *App) GuideDiagnosisUpgrade(in io.Reader) error {
	return a.MigrateDiagnosisStorage(DiagnosisMigrationOptions{guided: true}, in)
}

func (a *App) MigrateDiagnosisStorage(opts DiagnosisMigrationOptions, in io.Reader) error {
	if a.BP.Metadata.Product != "aivision" || a.Deferred != nil || !a.OBManaged() ||
		(a.Vars["OB_BACKEND"] != "seekdb" && a.Vars["OB_BACKEND"] != "oceanbase") {
		return errors.New("diagnosis storage migration requires the managed Docker product deployment")
	}
	if !opts.DryRun {
		unlock, err := state.AcquireDriverOwnershipLock(a.State.StateDir)
		if err != nil {
			return err
		}
		defer unlock()
	}
	if err := a.checkDeploymentDriver(); err != nil {
		return err
	}
	if a.savedLegacyStorage() {
		a.Vars[storageModeEnv] = "split"
		a.Overrides[storageModeEnv] = "split"
	}
	if err := a.ValidateDiagnosisStorage(); err != nil {
		return err
	}
	r, err := a.readMigration()
	if err != nil {
		return err
	}
	if opts.Rollback || opts.Resume {
		if r == nil || r.Phase == restored || (!opts.Rollback && (!r.pending() || r.Reverting)) {
			return errors.New("no matching interrupted migration or restorable deployment")
		}
		if r.Target != a.migrationTarget() {
			return errors.New("deployment settings changed; reuse the original release, blueprint and selectors")
		}
		if r.BackupSHA != "" {
			if err = a.verifySnapshot(r); err != nil {
				return err
			}
		}
		if err = a.validateRun(r, opts); err != nil {
			return err
		}
		action := "resume"
		if opts.Rollback {
			action = "rollback"
		}
		if err = a.confirmMigration(opts, in, r, action); err != nil {
			return err
		}
	} else {
		if r.pending() {
			return a.guardDiagnosisJournal()
		}
		r, err = a.migrationInventory(opts)
		if opts.guided && err != nil {
			return fmt.Errorf("upgrade paused before stopping services: %w; %s", err, a.diagnosisHint())
		}
		if err != nil || r == nil {
			return err
		}
		if err = a.confirmMigration(opts, in, r, "migrate"); err != nil || opts.DryRun {
			return err
		}
		// Writers may still have been draining while the operator read the
		// prompt. Reject a stale plan before creating a journal or stopping
		// services. The frozen scan still protects the actual transfer.
		if opts.guided {
			a.Log.Step("Rechecking the migration plan before stopping services.")
			current, err := a.scanStorage(r.Images[dataBackend], "")
			if err != nil {
				return fmt.Errorf("upgrade paused before stopping services: %w", err)
			}
			if !r.matchesInventory(current) {
				return errors.New("migration inventory changed during confirmation; services are still running. Pause writers, drain queues and rerun the upgrade to review the new plan")
			}
		}
		var raw [16]byte
		rand.Read(raw[:])
		r.ID = hex.EncodeToString(raw[:])
		if err = a.checkpoint(r, accepted); err != nil {
			return err
		}
	}
	r.Failure = ""
	if opts.Rollback {
		r.Reverting = true
		if err = a.checkpoint(r, r.Phase); err != nil {
			return err
		}
		err = a.revertMigration(r)
	} else {
		if err = a.EnsureDiagnosisStorageKey(); err == nil {
			err = a.advanceMigration(r)
		}
	}
	if err != nil {
		// Store only a fixed description. Lower-level errors can contain
		// credentials, paths or trace contents.
		r.Failure = r.failureStage()
		err = errors.Join(err, a.checkpoint(r, r.Phase))
		return fmt.Errorf("maintenance stopped at %s; keep producers paused, inspect aiv status, then run aiv migrate diagnosis-storage %s: %w", r.Phase, r.next(), err)
	}
	a.Log.OK("diagnosis storage %s; resume external producers after checking authenticated access", r.Phase)
	return nil
}

func rollbackBlockers(check string, scan diagnosis.Report) error {
	if scan.Blocked == 0 {
		return nil
	}
	var details strings.Builder
	fmt.Fprintf(&details, "blockers=%d", scan.Blocked)
	for _, key := range []string{
		"active_writers", "active_deletions", "running_tasks",
		"unverified_links", "withdrawn", "uncertain", "destination_conflicts", "trace_key_conflicts",
	} {
		fmt.Fprintf(&details, ", %s=%d", key, scan.Counts[key])
	}
	if scan.Counts["trace_key_conflicts"] != 0 {
		return fmt.Errorf("%s failed (%s). Preserve the affected rows and verify ownership of organization, Space and trace IDs that the business table treats as equal", check, details.String())
	}
	return fmt.Errorf("%s failed (%s). Drain active work and resolve any evidence conflicts before retrying", check, details.String())
}

func (a *App) migrationInventory(opts DiagnosisMigrationOptions) (*migrationRun, error) {
	meta, err := a.State.LoadMeta()
	if err != nil || meta.Namespace != a.State.Namespace || meta.DatastoreBackend != a.Vars["OB_BACKEND"] {
		return nil, errors.New("could not match the installed deployment metadata; use the original namespace, workdir and database")
	}
	previous, err := a.State.LoadVars()
	if err != nil {
		return nil, err
	}
	r := &migrationRun{Target: a.migrationTarget(), Phase: accepted, Previous: *meta, PreviousVars: previous, Containers: map[string]string{}, Images: map[string]string{}}
	if opts.guided {
		a.Log.Step("Checking diagnosis storage and preparing the selected release before stopping services.")
	}
	if err = a.validateRun(r, opts); err != nil {
		return nil, err
	}
	scan, err := a.scanStorage(r.Images[dataBackend], opts.Report)
	if err != nil {
		return nil, err
	}
	if !opts.guided || scan.Blocked != 0 {
		a.Log.Info("diagnosis storage=%s blockers=%d estimated extra bytes=%d", scan.State, scan.Blocked, scan.RequiredBytes)
		for _, key := range slices.Sorted(maps.Keys(scan.Counts)) {
			a.Log.Info("%s=%d", key, scan.Counts[key])
		}
	}
	if n := scan.Counts["legacy_key_outputs"]; n > 0 {
		a.Log.Warn("Review possible diagnosis outputs (%d) with key ID 'agentlens' and no publisher marker.", n)
		a.Log.Warn("Approve only if all historical writes went through a trusted ingest gateway and no regular SpaceKey in the affected Spaces ever used the 'agentlens' alias.")
	}
	if n := scan.Counts["legacy_key_conflicts"]; n > 0 {
		a.Log.Warn("Migration blocked by ownership conflicts (%d). Review legacy_key_conflicts in the private report (--dry-run --report FILE). Check job and task ownership and SpaceKey aliases before retrying.", n)
	}
	if n := scan.Counts["legacy_missing_jobs"]; n > 0 {
		a.Log.Warn("Migration blocked because %d historical outputs have no matching job. Review legacy_missing_jobs in the private report (--dry-run --report FILE) and check the original job metadata against a trusted backup.", n)
	}
	if n := scan.Counts["trace_key_conflicts"]; n > 0 {
		action := "Upgrade"
		if scan.State == "ready" {
			action = "Rollback"
		}
		a.Log.Warn("%s blocked by trace key conflicts (%d). The business table treats distinct trace keys as equal even when span IDs differ.", action, n)
		a.Log.Warn("Review trace_key_conflict entries in the private report (--dry-run --report FILE) and verify each trace's ownership before retrying.")
	}
	if scan.State == "ready" {
		if opts.guided {
			return nil, errors.New("the target already uses separate storage; verify the running provider and saved settings before retrying")
		}
		live, err := a.diagnosisProbe(r.Containers["signoz-ob"])
		if err != nil || live != scan.InstallationID || (meta.DiagnosisInstallation != "" && meta.DiagnosisInstallation != live) {
			return nil, errors.New("data backend disagrees with the ready installation")
		}
		a.Log.OK("diagnosis storage already migrated")
		return nil, nil
	}
	if scan.State != "legacy" || scan.Blocked != 0 || scan.Plan == "" || meta.DiagnosisInstallation != "" {
		return nil, errors.New("unsafe diagnosis storage inventory; review ownership, withdrawals, incomplete migrations and the selected database")
	}
	r.Plan, r.Installation, r.RequiredBytes = scan.Plan, scan.InstallationID, scan.RequiredBytes
	if err = a.checkBackupSpace(r); err != nil {
		return nil, err
	}
	if opts.guided {
		a.Log.Step("This upgrade requires a one-time migration of diagnosis data across all Spaces.")
		a.Log.Info("Deployment %s in %s (%s/signoz)", a.State.Namespace, a.State.Workdir, a.Vars["OB_BACKEND"])
		a.Log.Info("Business traces to keep: %d", scan.Counts["business_traces"])
		a.Log.Info("Diagnosis record versions to migrate: %d (feedback versions: %d)", scan.Counts["record_versions"], scan.Counts["feedback"])
		a.Log.Info("Task statistics to migrate: %d", scan.Counts["statistics"])
		if n := scan.Counts["datasets"] + scan.Counts["frozen_tasks"] + scan.Counts["quick_runs"]; n != 0 {
			a.Log.Warn("%d saved references point to diagnosis outputs and will no longer select business traces. To review them, cancel and %s --report ./diagnosis-inventory.jsonl", n, a.diagnosisHint())
		}
	}
	return r, nil
}

func (a *App) advanceMigration(r *migrationRun) error {
	if r.Phase == accepted {
		if err := a.parkConsumers(r); err != nil {
			return err
		}
		if err := a.checkpoint(r, frozen); err != nil {
			return err
		}
	}
	if err := a.verifyParked(r); err != nil {
		return err
	}
	// A crash after readiness can leave the new ingress or workers running.
	// Quiesce this run's staged containers before checking data again.
	if r.Phase == migrated || r.Phase == opening {
		if err := a.removeStaged(r); err != nil {
			return err
		}
	}
	if r.Phase == frozen {
		if err := a.snapshotMigration(r); err != nil {
			return err
		}
		if err := a.checkpoint(r, backedUp); err != nil {
			return err
		}
	}
	if err := a.startDatabase(r); err != nil {
		return err
	}
	image := r.Images["signoz-ob"]
	if r.Phase == backedUp || r.Phase == applying {
		if err := a.verifySnapshot(r); err != nil {
			return err
		}
		current, err := a.runStorageTool(image, "probe", "", "")
		if err != nil {
			return err
		}
		action := "resume"
		if current.State == "legacy" {
			frozenScan, err := a.runStorageTool(image, "scan", "", "")
			if err != nil || !r.matchesInventory(frozenScan) {
				return errors.New("inventory changed under freeze; roll back and review a fresh plan")
			}
			action = "apply"
		} else if r.Phase != applying || (current.State != "interrupted" && current.State != "ready") {
			return errors.New("unexpected storage state after backup")
		}
		if err = a.checkpoint(r, applying); err != nil {
			return err
		}
		if current.State != "ready" {
			result, err := a.runStorageTool(image, action, r.ID, r.Plan)
			if err != nil {
				return err
			}
			if result.State != "ready" {
				return errors.New("provider migration did not reach ready state")
			}
		}
		result, err := a.runStorageTool(image, "probe", "", "")
		if err != nil || !r.matchesReady(result) {
			return errors.New("migration did not produce the expected deployment")
		}
		r.Installation = result.InstallationID
		if err = a.checkpoint(r, migrated); err != nil {
			return err
		}
	}
	if r.Phase == opening || r.Phase == migrated {
		result, err := a.runStorageTool(image, "verify", r.ID, "")
		if err != nil || !r.matchesReady(result) {
			return errors.New("cannot verify the migrated installation before activating services")
		}
	}
	return a.activateMigration(r)
}

func (r *migrationRun) matchesInventory(report diagnosis.Report) bool {
	return report.State == "legacy" && report.Blocked == 0 && report.Plan == r.Plan && report.InstallationID == r.Installation
}

// The data provider allocates a new ID when upgrading a pre-marker database.
// From the first verified response onward, enforce that identity as well.
func (r *migrationRun) matchesReady(report diagnosis.Report) bool {
	return report.State == "ready" && report.RunID == r.ID && report.Plan == r.Plan && report.Stage == "done" &&
		report.InstallationID != "" && (r.Installation == "" || r.Installation == report.InstallationID)
}

func (r *migrationRun) matchesReverted(report diagnosis.Report) bool {
	return report.State == "legacy" && report.RunID == r.ID && report.Plan == r.Plan && report.Stage == "reverted" &&
		report.InstallationID != "" && (r.Installation == "" || r.Installation == report.InstallationID)
}
