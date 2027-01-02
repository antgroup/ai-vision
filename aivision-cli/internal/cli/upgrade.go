//go:build !windows

package cli

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	goruntime "runtime"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/deploy/runtime"
	"github.com/antgroup/ai-vision/aivision-cli/internal/state"
)

func cmdUpgrade(args []string) error {
	if len(args) == 1 && args[0] == "--capabilities" {
		fmt.Println(upgradeProtocol)
		return nil
	}
	fs := flag.NewFlagSet("upgrade", flag.ContinueOnError)
	dir := fs.String("from-dir", "", "trusted offline release directory with publisher checksums and CLI archive")
	workdir := fs.String("workdir", "", "existing deployment workdir")
	ns := fs.String("namespace", "", "existing managed Docker namespace")
	cliPath := fs.String("cli-path", "", "absolute permanent path ending in /aiv (defaults to the invoking CLI)")
	dry := fs.Bool("dry-run", false, "inspect the release and existing deployment without changing it")
	yes := fs.Bool("yes", false, "confirm exclusive maintenance window and verified backup")
	apply := fs.Bool("apply", false, "verified target CLI handoff")
	if err := fs.Parse(args); err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return nil
		}
		return err
	}
	if *dir == "" || fs.NArg() != 0 || *dry == *yes {
		return errors.New("use upgrade --from-dir DIR with exactly one of --dry-run or --yes")
	}
	if goruntime.GOOS != "linux" || goruntime.GOARCH != "amd64" {
		return errors.New("Docker upgrade currently requires Linux amd64")
	}
	for _, kv := range os.Environ() {
		if strings.HasPrefix(kv, envVarPrefix) {
			fmt.Fprintln(os.Stderr, "Ignoring AIV_VAR_* during upgrade.")
			break
		}
	}
	current, err := os.Executable()
	if err != nil {
		return err
	}
	if *cliPath == "" {
		*cliPath = current
	}
	stage, err := os.MkdirTemp("", "aiv-upgrade-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	kit, err := stageUpgrade(*dir, stage)
	if err != nil {
		return err
	}
	digest, err := upgradeDigest(current)
	if err != nil {
		return err
	}
	if kit.digest != digest {
		if *apply {
			return errors.New("upgrade handoff must run the verified target CLI")
		}
		mode := "--dry-run"
		if *yes {
			mode = "--yes"
		}
		child := exec.Command(kit.binary, "upgrade", "--apply", mode, "--from-dir", stage, "--cli-path", *cliPath,
			"--workdir", *workdir, "--namespace", *ns)
		child.Stdout, child.Stderr = os.Stdout, os.Stderr
		return child.Run()
	}
	s, err := selectedInstallation(*workdir, *ns)
	if err != nil {
		return err
	}
	if !*dry {
		unlock, err := s.AcquireDeploymentLock()
		if err != nil {
			return err
		}
		defer unlock()
		release, err := state.AcquireDriverOwnershipLock(s.StateDir)
		if err != nil {
			return err
		}
		defer release()
	}
	return executeUpgrade(s, kit, *cliPath, *dry, upgradeOperations{
		inspect: dockerInspector, verify: verifyRunningRelease, check: upgradePrerequisites,
		deploy: (*runtime.App).UpgradeLocked, replace: kit.install,
	})
}

func upgradePrerequisites(app *runtime.App) error {
	ctx, cancel := context.WithTimeout(app.Ctx, 15*time.Second)
	defer cancel()
	server, err := exec.CommandContext(ctx, app.Docker.Bin, "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}").Output()
	if err != nil || strings.TrimSpace(string(server)) != "linux/amd64" {
		return errors.New("upgrade requires a linux/amd64 Docker daemon")
	}
	return app.Gauge()
}

type upgradeOperations struct {
	check   func(*runtime.App) error
	inspect func(*runtime.App) inspectObject
	verify  func(*runtime.App, upgradeRelease) error
	deploy  func(*runtime.App) error
	replace func(string) error
}

func upgradeSettings(vars map[string]string) string {
	data, _ := json.Marshal(vars)
	return fmt.Sprintf("%x", sha256.Sum256(data))
}

func executeUpgrade(s *state.State, kit upgradeKit, path string, dry bool, ops upgradeOperations) error {
	source, release, err := currentInstallation(s)
	if err != nil {
		return err
	}
	before, err := snapshot(source, ops.inspect(source))
	if err != nil {
		return err
	}
	if err = ops.verify(source, release); err != nil {
		return err
	}
	desired := maps.Clone(source.Overrides)
	maps.Copy(desired, kit.overlay)
	target, err := upgradeApp(s, desired)
	if err != nil {
		return err
	}
	if _, err = checkImages(target, ops.inspect(target)); err != nil {
		return err
	}
	record, err := s.LoadUpgrade()
	if err != nil {
		return err
	}
	expected := upgradeSettings(desired)
	retry := record != nil && record.Phase != "completed"
	if retry {
		if record.Binary != kit.digest || record.Target != kit.release.Tag || record.Destination != path || record.Settings != expected {
			return errors.New("pending upgrade differs from this kit, CLI path or deployment settings")
		}
		if record.Phase != "cli_replace" && record.Phase != "deploying" {
			return errors.New("unknown upgrade recovery phase")
		}
		if !maps.Equal(desired, source.Overrides) || release.Tag != kit.release.Tag || (record.Phase == "cli_replace" && !maps.Equal(record.Containers, before)) {
			return errors.New("cannot confirm the committed upgrade, inspect service state before recovery")
		}
	} else if release.Tag != "v0.7.1" && !maps.Equal(desired, source.Overrides) {
		return errors.New("this offline upgrade path requires a v0.7.1 source")
	}
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 || !filepath.IsAbs(path) || filepath.Base(path) != "aiv" {
		return errors.New("supply the existing manually installed --cli-path /absolute/path/to/aiv")
	}
	selected, err := exec.LookPath("aiv")
	if err != nil {
		return errors.New("the permanent CLI must be on PATH")
	}
	installedDir, err := os.Stat(filepath.Dir(path))
	selectedDir, lookupErr := os.Stat(filepath.Dir(selected))
	if err != nil || lookupErr != nil || !os.SameFile(installedDir, selectedDir) {
		return errors.New("PATH selects a different permanent CLI directory")
	}
	if err = ops.check(target); err != nil {
		return errors.New("local Docker prerequisites failed before upgrade")
	}
	servicesReady := maps.Equal(desired, source.Overrides)
	fmt.Printf("Docker instance %s in %s, %s -> %s. Five services checked. Database, volumes and ports retained. CLI %s.\n", s.Namespace, s.Workdir, release.Tag, kit.release.Tag, path)
	installedDigest, err := upgradeDigest(path)
	if err != nil {
		return err
	}
	if servicesReady {
		if !retry && installedDigest == kit.digest {
			fmt.Println("Services and permanent CLI already up to date.")
			return nil
		}
		fmt.Println("Target services verified. Only permanent CLI replacement is pending.")
	}
	if dry {
		fmt.Println("Dry run complete. No service, deployment state or installed CLI changed.")
		return nil
	}
	fmt.Println("Confirmed by --yes: recoverable backup and exclusive maintenance access. Database migrations are forward-only.")
	if !retry {
		inputs, err := kit.preserve(s.UpgradeDir(), filepath.Join(s.StateDir, "vars.json"))
		if err != nil {
			return err
		}
		record = &state.UpgradeRecord{Schema: 1, Source: release.Tag, Phase: "deploying", Target: kit.release.Tag,
			Binary: kit.digest, Destination: path, Settings: expected, Inputs: inputs, Containers: before}
	}
	fmt.Printf("Private recovery inputs: %s. Journal: %s.\n", record.Inputs, filepath.Join(s.UpgradeDir(), "upgrade-state.json"))
	if !servicesReady {
		if err = s.SaveUpgrade(record); err != nil {
			return err
		}
		if err = ops.deploy(target); err != nil {
			return errors.New("service deployment failed, inspect the instance before continuing")
		}
		saved, installed, err := currentInstallation(s)
		if err != nil || !maps.Equal(saved.Overrides, desired) || installed.Tag != kit.release.Tag {
			return errors.New("failed to verify persisted upgrade configuration")
		}
		before, err = snapshot(saved, ops.inspect(saved))
		if err != nil {
			return err
		}
		if err = ops.verify(saved, kit.release); err != nil {
			return err
		}
	}
	// 只在持久化设置和实际服务均通过核验后记录独立的 CLI 重试点。
	record.Phase, record.Containers = "cli_replace", before
	if err = s.SaveUpgrade(record); err != nil {
		return err
	}
	if err = ops.replace(path); err != nil {
		return fmt.Errorf("services upgraded, CLI replacement failed. Retry the same upgrade command: %w", err)
	}
	record.Phase = "completed"
	if err = s.SaveUpgrade(record); err != nil {
		return err
	}
	fmt.Printf("Verified five services, retained the database and installed aiv %s.\n", kit.release.Version)
	return nil
}
