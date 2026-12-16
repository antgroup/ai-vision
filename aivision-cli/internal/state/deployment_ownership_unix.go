//go:build unix

package state

import (
	"fmt"
	"os"
	"syscall"
)

// AcquireDriverOwnershipLock serializes Docker and Compose mutations on the
// same canonical state directory. Closing the descriptor releases the lock.
func AcquireDriverOwnershipLock(stateDir string) (func(), error) {
	name, err := driverLockName(stateDir)
	if err != nil {
		return nil, fmt.Errorf("identify Docker/Compose deployment lock: %w", err)
	}
	root, err := os.OpenRoot(driverLockDirectory)
	if err != nil {
		return nil, fmt.Errorf("open Docker/Compose lock directory: %w", err)
	}
	defer root.Close()
	release, err := acquireDriverLock(root, name, func() error { return verifyDriverLockDirectory(root) })
	if err != nil {
		return nil, fmt.Errorf("lock Docker/Compose deployment ownership: %w", err)
	}
	return release, nil
}

func verifyDriverLockDirectory(root *os.Root) error {
	info, err := root.Stat(".")
	if err != nil {
		return err
	}
	current, err := os.Stat(driverLockDirectory)
	if err != nil {
		return err
	}
	raw, ok := info.Sys().(*syscall.Stat_t)
	if !ok || raw.Uid != 0 || !info.IsDir() || info.Mode()&os.ModeSticky == 0 || !os.SameFile(info, current) {
		return fmt.Errorf("expected a stable, root-owned sticky Docker/Compose lock directory")
	}
	return nil
}

func acquireDriverLock(root *os.Root, name string, verifyDirectory func() error) (func(), error) {
	if err := verifyDirectory(); err != nil {
		return nil, err
	}
	const flags = os.O_RDONLY | syscall.O_NOFOLLOW | syscall.O_NONBLOCK
	file, err := root.OpenFile(name, flags|os.O_CREATE|os.O_EXCL, 0o644)
	if os.IsExist(err) {
		file, err = root.OpenFile(name, flags, 0)
	}
	if err != nil {
		return nil, err
	}
	return lockRecordFile(file, name, func() error {
		if err := verifyDirectory(); err != nil {
			return err
		}
		if err := verifyRecordFile(root, name, file); err != nil {
			return err
		}
		info, err := file.Stat()
		if err != nil {
			return err
		}
		raw, ok := info.Sys().(*syscall.Stat_t)
		if !ok || raw.Nlink != 1 || info.Mode().Perm()&0o022 != 0 {
			return fmt.Errorf("unsafe Docker/Compose deployment lock file %s", name)
		}
		return nil
	})
}
