//go:build !windows

package cli

import (
	"errors"
	"flag"
	"fmt"
	"os"

	"github.com/antgroup/ai-vision/aivision-cli/internal/auth"
	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
)

// The command still owns the deployment lock. Cast has released the driver
// lock, so the migration can acquire it and deploy the selected release once.
func offerDiagnosisUpgrade(app *runtime.App, g *globalOpts, err error) error {
	var check *runtime.DiagnosisUpgradeCheck
	if !errors.As(err, &check) || g.resetVars || g.force || !auth.Interactive() || !auth.IsTerminal(os.Stdout) {
		return err
	}
	return app.GuideDiagnosisUpgrade(os.Stdin)
}

func cmdMigrate(args []string) error {
	if len(args) == 0 || args[0] != "diagnosis-storage" {
		return fmt.Errorf("usage: aiv migrate diagnosis-storage [--dry-run | --resume | --rollback] [deployment selectors]")
	}
	fs := flag.NewFlagSet("migrate diagnosis-storage", flag.ContinueOnError)
	g := registerGlobal(fs)
	registerTarget(fs, g)
	var opts runtime.DiagnosisMigrationOptions
	fs.BoolVar(&opts.DryRun, "dry-run", false, "read-only inventory and confirmation code")
	fs.StringVar(&opts.Report, "report", "", "save the private dry-run manifest to a new local file")
	fs.BoolVar(&opts.Resume, "resume", false, "resume the interrupted deployment with identical selectors")
	fs.BoolVar(&opts.Rollback, "rollback", false, "restore the previous release after reconciling new writes")
	fs.StringVar(&opts.Confirm, "confirm", "", "confirm the exact displayed operation after pausing producers and checking backups")
	if err := fs.Parse(args[1:]); err != nil {
		return err
	}
	if err := validateTarget("migrate", fs, g); err != nil {
		return err
	}
	if g.target != "docker" || (!opts.DryRun && opts.Report != "") || g.resetVars || g.force || fs.NArg() != 0 ||
		(opts.DryRun && (opts.Resume || opts.Rollback || opts.Confirm != "")) || (opts.Resume && opts.Rollback) {
		return fmt.Errorf("use the original managed Docker deployment with one of --dry-run [--report FILE], --resume or --rollback; --force and --reset-vars are disabled")
	}
	if !opts.DryRun {
		unlock, err := lockDeployment(g)
		if err != nil {
			return err
		}
		defer unlock()
	}
	app, err := buildApp(g)
	if err != nil {
		return err
	}
	return app.MigrateDiagnosisStorage(opts, os.Stdin)
}
