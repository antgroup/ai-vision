//go:build !windows

package upgrade

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/components"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

type Options struct {
	HostCLI, BaseURL     string
	DryRun, Yes, SkipCLI bool
}

type operation struct {
	app                            *runtime.App
	kit                            *releasekit.Kit
	record                         *record
	original                       map[string]string
	originalDB, platform, endpoint string
	baseURL                        string
	allTarget                      bool
}

// Run acquires the shared deployment lock before the driver lock. Legacy
// v0.7.1 has no deployment lock. In that case preflight under the driver lock
// first, then revalidate the approved plan under both locks before applying.
func Run(ctx context.Context, s *state.State, embedded string, kit *releasekit.Kit, opts Options) error {
	unlock, err := s.InspectDeploymentLock()
	if err != nil {
		return err
	}
	var confirmed *operation
	if unlock == nil && !opts.DryRun {
		release, err := state.AcquireDriverOwnershipLock(s.StateDir)
		if err != nil {
			return err
		}
		confirmed, err = prepare(ctx, s, embedded, kit, opts, nil)
		release()
		if err != nil || confirmed == nil {
			return err
		}
		unlock, err = s.AcquireDeploymentLock()
		if err != nil {
			return err
		}
	}
	if unlock != nil {
		defer unlock()
	}
	release, err := state.AcquireDriverOwnershipLock(s.StateDir)
	if err != nil {
		return err
	}
	defer release()
	o, err := prepare(ctx, s, embedded, kit, opts, confirmed)
	if err != nil || o == nil {
		return err
	}
	return o.finish(opts)
}

// A nil plan is a successful read-only inspection or an exact-version no-op.
func prepare(ctx context.Context, s *state.State, embedded string, kit *releasekit.Kit, opts Options, confirmed *operation) (*operation, error) {
	o, err := admit(ctx, s, embedded, kit, opts.BaseURL)
	if err != nil {
		return nil, err
	}
	r := o.record
	if confirmed == nil {
		current := r.Source.Tag
		if r.Stage == cliReplace {
			current = r.Target.Tag
		}
		fmt.Printf("Docker / OceanBase CE: namespace=%s workdir=%s current=%s target=%s build=%s\n",
			s.Namespace, s.Workdir, current, r.Target.Tag, r.Target.Build)
		fmt.Printf("Preserve database %s, named volumes, metastore, ports and private settings.\n", r.Database)
		if r.Stage != "" {
			fmt.Println("Resuming verified upgrade stage:", r.Stage)
		}
	}
	if err := o.app.Gauge(); err != nil {
		return nil, errors.New("Docker gauge failed; verify Docker, deployment ownership and prerequisites")
	}
	same := r.Source.Version == r.Target.Version
	verified := r.Stage == cliReplace || same
	allTarget, err := o.inventory(verified)
	if err != nil {
		return nil, fmt.Errorf("upgrade preflight: %w", err)
	}
	if confirmed != nil && (!reflect.DeepEqual(confirmed.record, r) || !maps.Equal(confirmed.original, o.original) || confirmed.platform != o.platform) {
		return nil, errors.New("deployment changed while acquiring its first lock; inspect and confirm again")
	}
	if allTarget {
		if err := verifyVersion(ctx, o.endpoint, r.Target); err != nil {
			return nil, err
		}
	} else if r.Stage == "" {
		if err := verifyVersion(ctx, o.endpoint, r.Source); err != nil {
			return nil, err
		}
	}
	if same {
		fmt.Println("Already up to date. Verified running services and persisted deployment.")
		return nil, nil
	}
	if r.Stage == cliReplace {
		fmt.Println("Services and persisted state verified. Permanent host CLI replacement pending.")
	}
	if opts.DryRun {
		if err := o.prepareImages(false); err != nil {
			return nil, err
		}
		if r.Stage != "" && !allTarget {
			fmt.Println("Dry run complete. Matching interrupted deployment requires a guarded restart.")
		} else {
			fmt.Println("Dry run complete. Local images and deployment verified. No changes made.")
		}
		return nil, nil
	}
	if confirmed == nil {
		if err := confirm(ctx, s.Namespace, opts.Yes); err != nil {
			return nil, err
		}
	}
	if err := o.prepareImages(r.Stage == "" && confirmed == nil); err != nil {
		return nil, err
	}
	o.allTarget = allTarget
	return o, nil
}

func (o *operation) finish(opts Options) error {
	r, kit := o.record, o.kit
	if err := o.app.Ctx.Err(); err != nil {
		return err
	}
	if r.Stage == cliReplace {
		if err := r.verifyState(o.app.State, o.app.Overrides); err != nil {
			return err
		}
	} else {
		if err := o.apply(); err != nil {
			fmt.Println("Service upgrade or verification incomplete. Permanent CLI untouched.")
			o.recoveryInstructions()
			return err
		}
	}
	fmt.Println("Services: upgraded and healthy. OceanBase image and storage verified.")
	fmt.Println("Verification: persisted configuration and /api/v1/version match the target release.")
	if opts.SkipCLI {
		fmt.Println("Permanent CLI: skipped (--no-cli-replace).")
	} else {
		if err := replaceCLI(o.app.Ctx, kit, opts.HostCLI, r.Kit); err != nil {
			fmt.Printf("Permanent CLI: not updated (%v). Only CLI replacement remains; retry after fixing the installation path. Services will not restart.\n", err)
			o.recoveryInstructions()
			return errors.New("permanent CLI replacement pending")
		}
		fmt.Printf("Permanent CLI: updated %s to %s. Check command -v aiv and aiv --version in a fresh terminal.\n", opts.HostCLI, r.Target.Tag)
	}
	if err := r.advance(completed); err != nil {
		o.recoveryInstructions()
		return err
	}
	// A retry may have been launched directly from the preserved kit.
	if src, err := os.Stat(kit.Source); err == nil {
		if preserved, err := os.Stat(r.Kit); err == nil && !os.SameFile(src, preserved) {
			for name := range kit.Hashes {
				os.Remove(filepath.Join(r.Kit, name))
			}
			if err := os.Remove(r.Kit); err != nil {
				fmt.Println("Review the remaining recovery files:", r.Kit)
			}
		}
	}
	if err := os.Remove(filepath.Join(r.dir(), snapshotName)); err != nil {
		fmt.Println("Remove the completed private snapshot:", filepath.Join(r.dir(), snapshotName))
	}
	fmt.Println("Verify the retained account, SpaceKeys, historical traces, diagnosis records and a new OTLP write and read.")
	return nil
}

func admit(ctx context.Context, s *state.State, embedded string, kit *releasekit.Kit, baseURL string) (*operation, error) {
	meta, err := deploymentMeta(s)
	if err != nil {
		return nil, err
	}
	saved, err := s.LoadVars()
	if err != nil {
		return nil, errors.New("restore the original state/vars.json before upgrading")
	}
	r, original, err := loadRecord(s, kit, meta, saved)
	if err != nil {
		return nil, err
	}
	if releasekit.Compare(r.Source.Version, "0.7.1") < 0 {
		return nil, errors.New("source predates v0.7.1; use the manual procedure in docs/version-info.md")
	}
	order := releasekit.Compare(r.Target.Version, r.Source.Version)
	if order < 0 {
		return nil, errors.New("schema migrations are forward-only; restore the pre-upgrade backup to downgrade")
	}
	if order == 0 && (!reflect.DeepEqual(r.Source, r.Target) || r.Stage != "") {
		return nil, errors.New("the same product version identifies a different release or unfinished upgrade")
	}
	vars := maps.Clone(original)
	for key, value := range kit.Overrides {
		setPin(vars, key, value)
	}
	app, err := targetApp(ctx, s, embedded, r.OriginalMeta, vars)
	if err != nil {
		return nil, err
	}
	o := &operation{app: app, kit: kit, record: r, original: original, originalDB: app.Vars["OB_IMAGE"], baseURL: baseURL}
	o.endpoint, err = versionEndpoint(baseURL, app.Vars["FE_PORT"])
	if err != nil {
		return nil, err
	}
	o.platform, err = activePlatform(app)
	if err != nil {
		return nil, err
	}
	if err := o.pinDatabase(); err != nil {
		return nil, err
	}
	if r.Stage == cliReplace || order == 0 {
		if !maps.Equal(saved, vars) || r.Stage == cliReplace && !reflect.DeepEqual(meta, r.TargetMeta) {
			return nil, errors.New("persisted target identity or private settings drifted; refusing automatic changes")
		}
	} else if !maps.Equal(saved, original) && (r.Stage != verifying || !maps.Equal(saved, vars)) {
		return nil, errors.New("saved configuration differs from the verified interrupted upgrade")
	}
	return o, nil
}

// Preserve the original spelling of saved settings, including role aliases.
func setPin(vars map[string]string, key, value string) {
	alias := components.DisplayVar(key)
	if _, exists := vars[alias]; exists {
		vars[alias] = value
		if _, legacy := vars[key]; !legacy {
			return
		}
	}
	vars[key] = value
}

func confirm(ctx context.Context, namespace string, yes bool) error {
	fmt.Println("Migrations are forward-only. Confirm a recoverable database and metastore backup and exclusive maintenance access. v0.7.1 Docker clients and external scripts do not honor these locks.")
	if yes {
		fmt.Println("Backup and exclusive access confirmed with --yes.")
		return nil
	}
	fmt.Printf("Type the namespace %q to proceed: ", namespace)
	confirmed := make(chan bool, 1)
	go func() {
		line, err := bufio.NewReader(os.Stdin).ReadString('\n')
		confirmed <- err == nil && strings.TrimSpace(line) == namespace
	}()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case yes := <-confirmed:
		if !yes {
			return errors.New("upgrade cancelled before apply")
		}
	}
	return nil
}

func (o *operation) apply() error {
	r, a := o.record, o.app
	if r.Stage == "" {
		saved, err := a.State.LoadVars()
		meta, metaErr := deploymentMeta(a.State)
		if err != nil || metaErr != nil || !maps.Equal(saved, o.original) || !reflect.DeepEqual(meta, r.OriginalMeta) {
			return errors.New("deployment configuration changed after preflight")
		}
		if err := r.begin(o.kit, o.original); err != nil {
			return err
		}
	}
	// Once migrations and discovery finish, persist the intended metadata in
	// the journal first. A retry can then repair either file without a recast.
	persist := func(meta state.DeployMeta) error {
		if !sameInstance(r.OriginalMeta, &meta) {
			return errors.New("deployment identity or discovered organization changed")
		}
		// A previously finished cast may need another guarded start if
		// a target container was lost during verification. Keep the original
		// completion timestamp across that retry and any split state writes.
		if r.TargetMeta == nil {
			r.TargetMeta = &meta
			if err := r.advance(verifying); err != nil {
				return err
			}
		}
		return r.persist(a.State, a.Overrides)
	}
	if o.allTarget {
		if r.TargetMeta == nil {
			meta := *r.OriginalMeta
			meta.DeployedAt = time.Now().Format(time.RFC3339)
			if err := persist(meta); err != nil {
				return err
			}
		} else if err := r.verifyState(a.State, a.Overrides); err != nil {
			if err := r.persist(a.State, a.Overrides); err != nil {
				return err
			}
		}
	} else {
		fmt.Println("Applying verified local images with guarded Docker shutdown and startup.")
		afterStop := func() error {
			if r.Stage == verifying {
				return nil
			}
			return r.advance(applying)
		}
		var persistErr error
		hooks := runtime.UpgradeHooks{
			AfterStop: afterStop,
			Persist: func(meta state.DeployMeta) error {
				persistErr = persist(meta)
				return persistErr
			},
		}
		if r.Stage == stopping {
			hooks.SourceIDs = r.SourceIDs
		}
		err := a.UpgradeLocked(hooks)
		if err != nil {
			if persistErr != nil {
				return fmt.Errorf("persist upgraded deployment: %w", persistErr)
			}
			return fmt.Errorf("Docker lifecycle failed during %s; inspect service logs privately and resolve any pending stop", r.Stage)
		}
	}
	if err := r.verifyState(a.State, a.Overrides); err != nil {
		return err
	}
	if _, err := o.inventory(true); err != nil {
		return err
	}
	if err := verifyVersion(a.Ctx, o.endpoint, r.Target); err != nil {
		return err
	}
	return r.advance(cliReplace)
}

func shellQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", "'\\''") + "'" }

func (o *operation) recoveryInstructions() {
	r := o.record
	if r.Stage == "" {
		return
	}
	fmt.Printf("Recovery record: %s\nOriginal settings: %s\nVerified kit: %s\n",
		filepath.Join(r.dir(), recordName), filepath.Join(r.dir(), snapshotName), r.Kit)
	command := fmt.Sprintf("%s upgrade --from-dir %s --workdir %s --namespace %s",
		shellQuote(filepath.Join(r.Kit, "aiv")), shellQuote(r.Kit), shellQuote(o.app.State.Workdir), shellQuote(r.Namespace))
	if o.baseURL != "" {
		command += " --base-url " + shellQuote(o.baseURL)
	}
	fmt.Println("Retry:", command)
	if r.Stage == stopping {
		fmt.Println("Inspect state/lifecycle-stops/ and the failed application's logs. Repair it for a clean stop or explicitly remove that failed container. Keep the stop record and the running database, then retry the same kit.")
	} else if r.Stage != cliReplace {
		fmt.Println("If retry cannot resolve a migration failure, stop the deployment, restore the pre-upgrade database and metastore backups, then restore original-vars.json as state/vars.json and use the recorded source images.")
	}
}
