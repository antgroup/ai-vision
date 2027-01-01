//go:build !windows

package cli

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/upgrade"
	"github.com/antgroup/ai-vision/aivision-cli/internal/distribution"
	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
)

type upgradeCapabilities struct {
	Protocol int  `json:"protocol"`
	Apply    bool `json:"upgrade_apply"`
	Native   bool `json:"native_distribution"`
}

var supportedUpgrade = upgradeCapabilities{Protocol: 1, Apply: true, Native: distribution.NativeOnly}

func cmdUpgrade(args []string) error {
	if len(args) == 1 && args[0] == "--capabilities" {
		return json.NewEncoder(os.Stdout).Encode(supportedUpgrade)
	}
	var opts upgrade.Options
	var dir, namespace, workdir, expected string
	fs := flag.NewFlagSet("upgrade", flag.ContinueOnError)
	apply := len(args) > 0 && args[0] == "--apply"
	if apply {
		args = args[1:]
		fs.StringVar(&dir, "kit", "", "verified local release kit")
		fs.StringVar(&expected, "kit-sha256", "", "checksum inventory verified by the calling CLI")
		fs.StringVar(&opts.HostCLI, "host-cli", "", "permanent aiv path selected by the caller")
	} else {
		fs.StringVar(&dir, "from-dir", "", "complete local release kit for managed Docker OceanBase CE")
		fs.Usage = func() {
			fmt.Fprintln(fs.Output(), "Usage: aiv upgrade --from-dir DIR [options]")
			fmt.Fprintln(fs.Output(), "Inspect with --dry-run. Apply requires recoverable backups and exclusive maintenance access.")
			fs.PrintDefaults()
		}
	}
	fs.StringVar(&namespace, "namespace", "", "original deployment namespace (default: discover one)")
	fs.StringVar(&workdir, "workdir", "", "original workdir (default: ~/.aivision/forge)")
	fs.StringVar(&opts.BaseURL, "base-url", "", "origin for /api/v1/version (default: local frontend)")
	fs.BoolVar(&opts.DryRun, "dry-run", false, "inspect the deployment and cached images without changes")
	fs.BoolVar(&opts.Yes, "yes", false, "confirm recoverable backups and exclusive maintenance access")
	fs.BoolVar(&opts.SkipCLI, "no-cli-replace", false, "leave the permanent CLI to its installation manager")
	if err := fs.Parse(args); err != nil {
		return err
	}
	if fs.NArg() != 0 || dir == "" {
		return errors.New("usage: aiv upgrade --from-dir DIR [--namespace NAME] [--workdir DIR] [--dry-run | --yes]")
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	instance, err := upgrade.Discover(ctx, defaultBlueprintYAML, workdir, namespace)
	if err != nil {
		return fmt.Errorf("%w; see docs/version-info.md for manual maintenance", err)
	}
	source, err := filepath.Abs(dir)
	if err != nil {
		return err
	}
	stage, err := os.MkdirTemp("", ".aiv-upgrade-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	kit, err := releasekit.Stage(ctx, source, stage)
	if err != nil {
		return err
	}
	if apply && expected != kit.Hashes["SHA256SUMS"] {
		return errors.New("release kit changed during upgrade handoff")
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	path, err := filepath.EvalSymlinks(exe)
	if err != nil {
		return err
	}
	digest, err := releasekit.BinaryDigest(path)
	if err != nil {
		return err
	}
	if !apply {
		// A directly invoked older host CLI must be the entry that wins on
		// PATH. A bootstrapped target, by contrast, lives outside PATH.
		hostName := "aiv"
		if digest != kit.Hashes["aiv"] && filepath.Base(os.Args[0]) == "aiv" {
			hostName = os.Args[0]
		}
		if host, err := exec.LookPath(hostName); err == nil {
			opts.HostCLI, err = filepath.Abs(host)
			if err != nil {
				return err
			}
		}
	}
	if digest != kit.Hashes["aiv"] {
		if apply {
			return errors.New("upgrade handoff rejected: running CLI differs from the verified kit")
		}
		return handoffUpgrade(ctx, kit, source, instance.Workdir, instance.Namespace, opts)
	}
	if err := kit.CheckBuild(); err != nil {
		return err
	}
	if Version != kit.Manifest.Version {
		return errors.New("running CLI version differs from the verified release")
	}
	for _, pair := range os.Environ() {
		if strings.HasPrefix(pair, envVarPrefix) {
			fmt.Println("Ignoring AIV_VAR_* overrides. Using the installed private settings.")
			break
		}
	}
	return upgrade.Run(ctx, instance, defaultBlueprintYAML, kit, opts)
}

// Run only the verified target executable. It checks the complete kit and its
// own digest again before it may acquire locks and interpret deployment state.
func handoffUpgrade(ctx context.Context, kit *releasekit.Kit, source, workdir, namespace string, opts upgrade.Options) error {
	probeCtx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	probe := exec.CommandContext(probeCtx, kit.Binary(), "upgrade", "--capabilities")
	probe.WaitDelay = time.Second
	out, err := probe.Output()
	var got upgradeCapabilities
	if err != nil || json.Unmarshal(out, &got) != nil || got != supportedUpgrade {
		return fmt.Errorf("target %s does not support the required aiv upgrade --apply protocol; choose an upgrade-capable kit or see docs/version-info.md", kit.Manifest.Tag)
	}
	if err := kit.CheckBuild(); err != nil {
		return err
	}
	args := []string{"upgrade", "--apply", "--kit", source, "--kit-sha256", kit.Hashes["SHA256SUMS"], "--host-cli", opts.HostCLI,
		"--workdir", workdir, "--namespace", namespace, "--base-url", opts.BaseURL}
	if opts.DryRun {
		args = append(args, "--dry-run")
	}
	if opts.Yes {
		args = append(args, "--yes")
	}
	if opts.SkipCLI {
		args = append(args, "--no-cli-replace")
	}
	cmd := exec.CommandContext(ctx, kit.Binary(), args...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = os.Stdin, os.Stdout, os.Stderr
	cmd.Cancel = func() error { return cmd.Process.Signal(os.Interrupt) }
	cmd.WaitDelay = 30 * time.Second
	return cmd.Run()
}
