//go:build !windows

package upgrade

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/antgroup/ai-vision/aivision-cli/internal/releasekit"
)

// Compare the winning directory entry, not just the old file's inode. Another
// hard link to the old executable would otherwise keep winning after rename.
func checkHostPath(path string) (os.FileInfo, error) {
	if !filepath.IsAbs(path) || filepath.Base(path) != "aiv" {
		return nil, errors.New("place the permanent aiv on PATH")
	}
	selected, err := exec.LookPath("aiv")
	if err != nil {
		return nil, errors.New("aiv is missing from PATH")
	}
	actual, err := os.Stat(filepath.Dir(selected))
	dir, dirErr := os.Stat(filepath.Dir(path))
	if err != nil || dirErr != nil || !os.SameFile(actual, dir) {
		return nil, fmt.Errorf("PATH selects %s instead of %s", selected, path)
	}
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
		return nil, errors.New("expected a regular executable; use the original manager for a symlink")
	}
	return info, nil
}

func manualInstall(ctx context.Context, path string) error {
	resolved, err := filepath.EvalSymlinks(path)
	if err != nil {
		return err
	}
	managed := errors.New("use the original package manager to update aiv")
	for _, prefix := range []string{"/usr/bin/", "/opt/homebrew/", "/usr/local/Cellar/", "/nix/store/", "/snap/"} {
		if strings.HasPrefix(resolved, prefix) {
			return managed
		}
	}
	for _, args := range [][]string{{"dpkg-query", "-S", resolved}, {"rpm", "-qf", resolved}, {"pacman", "-Qo", resolved}} {
		if _, err := exec.LookPath(args[0]); err != nil {
			continue
		}
		probeCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
		err := exec.CommandContext(probeCtx, args[0], args[1:]...).Run()
		cancel()
		var exit *exec.ExitError
		if !errors.As(err, &exit) || exit.ExitCode() != 1 {
			return managed
		}
	}
	return nil
}

func verifyBinary(ctx context.Context, kit *releasekit.Kit, path string) error {
	got, err := releasekit.BinaryDigest(path)
	if err != nil || got != kit.Hashes["aiv"] {
		return errors.New("CLI SHA-256 differs from the verified archive")
	}
	return releasekit.VerifyCLIVersion(ctx, path, kit.Manifest.Version, 30*time.Second)
}

func replaceCLI(ctx context.Context, kit *releasekit.Kit, path, recoveryKit string) error {
	old, err := checkHostPath(path)
	if err != nil {
		return err
	}
	for _, dir := range []string{kit.Source, recoveryKit} {
		if input, err := os.Stat(filepath.Join(dir, "aiv")); err == nil && os.SameFile(input, old) {
			return errors.New("choose the permanent aiv outside the release kit")
		}
	}
	if err := manualInstall(ctx, path); err != nil {
		return err
	}
	if hash, err := releasekit.BinaryDigest(path); err == nil && hash == kit.Hashes["aiv"] {
		return verifyBinary(ctx, kit, path)
	}
	// PATH may contain an unrelated executable with the same name.
	probe, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	cmd := exec.CommandContext(probe, path, "--version")
	cmd.WaitDelay = time.Second
	out, err := cmd.Output()
	fields := strings.Fields(string(out))
	if err != nil || len(fields) != 2 || fields[0] != "aiv" {
		return errors.New("could not identify the permanent aiv executable")
	}
	dir, err := os.MkdirTemp(filepath.Dir(path), ".aiv-install-")
	if err != nil {
		return fmt.Errorf("permanent CLI directory must be writable: %w", err)
	}
	staged, backup := filepath.Join(dir, "aiv"), filepath.Join(dir, "previous-aiv")
	defer os.Remove(dir) // a successful update retains the previous executable
	defer os.Remove(staged)
	if _, err := releasekit.CopyChecked(kit.Binary(), staged, 128<<20); err != nil {
		return err
	}
	if err := os.Chmod(staged, old.Mode().Perm()); err != nil {
		return err
	}
	if err := verifyBinary(ctx, kit, staged); err != nil {
		return err
	}
	current, err := checkHostPath(path)
	if err != nil || !os.SameFile(old, current) {
		return errors.New("permanent CLI changed during staging")
	}
	if err := os.Link(path, backup); err != nil {
		return fmt.Errorf("back up permanent CLI: %w", err)
	}
	if err := os.Rename(staged, path); err != nil {
		os.Remove(backup)
		return err
	}
	_, err = checkHostPath(path)
	if err == nil {
		err = verifyBinary(ctx, kit, path)
	}
	if err != nil {
		if revert := os.Rename(backup, path); revert != nil {
			return fmt.Errorf("restore the previous CLI from %s: %w", backup, revert)
		}
		return fmt.Errorf("restored the previous CLI after verification failed: %w", err)
	}
	fmt.Println("Previous CLI backup:", backup)
	return nil
}
