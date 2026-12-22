package state

import (
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
)

// Use the system's shared local directory, regardless of TMPDIR or the caller.
const driverLockDirectory = "/tmp"

// CanonicalDeploymentPath resolves symlinks in existing ancestors, including
// macOS /var and /tmp aliases, while retaining components not yet created.
func CanonicalDeploymentPath(path string) (string, error) {
	absolute, err := filepath.Abs(path)
	if err != nil {
		return "", err
	}
	return resolveDeploymentPath(absolute, 0)
}

func resolveDeploymentPath(path string, links int) (string, error) {
	if links >= 255 {
		return "", fmt.Errorf("too many symbolic links in deployment path")
	}
	resolved, err := filepath.EvalSymlinks(path)
	if err == nil {
		return resolved, nil
	}
	if !os.IsNotExist(err) {
		return "", err
	}
	parent := filepath.Dir(path)
	if parent == path {
		return "", err
	}
	resolved, err = resolveDeploymentPath(parent, links)
	if err != nil {
		return "", err
	}
	entry := filepath.Join(resolved, filepath.Base(path))
	target, err := os.Readlink(entry)
	if err == nil {
		if !filepath.IsAbs(target) {
			target = filepath.Join(resolved, target)
		}
		return resolveDeploymentPath(target, links+1)
	}
	if _, err := os.Lstat(entry); err != nil && !os.IsNotExist(err) {
		return "", err
	}
	return entry, nil
}

func driverLockName(stateDir string) (string, error) {
	path, err := CanonicalDeploymentPath(stateDir)
	if err != nil {
		return "", err
	}
	key, err := driverLockPathKey(path)
	if err != nil {
		return "", err
	}
	return fmt.Sprintf(".aivision-driver-%x.lock", sha256.Sum256([]byte(key))), nil
}

// ProtectDriverLocksFromPurge refuses to remove or rename any directory
// containing the shared lock directory. Compare directory identities so that
// symlink and case aliases of the lock directory's ancestors are also covered.
func ProtectDriverLocksFromPurge(target os.FileInfo) error {
	anchor, err := filepath.EvalSymlinks(driverLockDirectory)
	if err != nil {
		return fmt.Errorf("resolve Docker/Compose lock directory: %w", err)
	}
	for path := anchor; ; path = filepath.Dir(path) {
		info, err := os.Stat(path)
		if err != nil {
			return fmt.Errorf("check Docker/Compose lock directory ancestry: %w", err)
		}
		if os.SameFile(target, info) {
			return fmt.Errorf("purge target contains the shared Docker/Compose lock directory")
		}
		if filepath.Dir(path) == path {
			return nil
		}
	}
}
