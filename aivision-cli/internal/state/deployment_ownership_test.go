//go:build unix

package state

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"
)

func TestDriverOwnershipLockRecoversAfterProcessDeath(t *testing.T) {
	if path := os.Getenv("AIV_TEST_DRIVER_LOCK_PATH"); path != "" {
		release, err := AcquireDriverOwnershipLock(path)
		if err != nil {
			t.Fatal(err)
		}
		defer release()
		fmt.Println("holding")
		_, _ = bufio.NewReader(os.Stdin).ReadString('\n')
		return
	}
	deployment := NewState(t.TempDir(), "sample")
	if err := deployment.EnsureDirs(); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestDriverOwnershipLockRecoversAfterProcessDeath$")
	cmd.Env = append(os.Environ(), "AIV_TEST_DRIVER_LOCK_PATH="+deployment.StateDir)
	in, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	defer in.Close()
	out, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	ready := make(chan string, 1)
	go func() { line, _ := bufio.NewReader(out).ReadString('\n'); ready <- line }()
	select {
	case line := <-ready:
		if line != "holding\n" {
			t.Fatalf("lock holder: %q", line)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("lock holder did not publish barrier")
	}
	name, err := driverLockName(deployment.StateDir)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(driverLockDirectory, name)
	before, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	// Even removal of every namespace file must not replace the lock inode.
	if err := deployment.RemoveAll(); err != nil {
		t.Fatal(err)
	}
	if after, err := os.Stat(path); err != nil || !os.SameFile(before, after) {
		t.Fatalf("purge replaced the lock: %v", err)
	}
	if err := cmd.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	_ = cmd.Wait()
	release, err := AcquireDriverOwnershipLock(deployment.StateDir)
	if err != nil {
		t.Fatalf("cannot recover after SIGKILL: %v", err)
	}
	release()
}

func TestDriverOwnershipLockSurvivesNestedPurge(t *testing.T) {
	for _, alias := range []bool{false, true} {
		t.Run(fmt.Sprintf("symlink=%t", alias), func(t *testing.T) {
			outer := NewState(t.TempDir(), "outer")
			target := filepath.Join(outer.Root, "inner", "namespace", "state")
			if err := os.MkdirAll(target, 0700); err != nil {
				t.Fatal(err)
			}
			path := target
			if alias {
				path = outer.StateDir
				if err := os.Symlink(target, path); err != nil {
					t.Fatal(err)
				}
			}
			release, err := AcquireDriverOwnershipLock(path)
			if err != nil {
				t.Fatal(err)
			}
			release = sync.OnceFunc(release)
			t.Cleanup(release)
			if err := outer.RemoveAll(); err != nil {
				t.Fatal(err)
			}
			other, err := AcquireDriverOwnershipLock(filepath.Join(outer.Root, "different", "state"))
			if err != nil {
				t.Fatalf("unrelated deployment was blocked: %v", err)
			}
			other()
			if second, err := AcquireDriverOwnershipLock(target); err == nil {
				second()
				t.Fatal("purge made the locked state available to a second owner")
			} else if !strings.Contains(err.Error(), "timed out") {
				t.Fatal(err)
			}
			release()
			again, err := AcquireDriverOwnershipLock(target)
			if err != nil {
				t.Fatal(err)
			}
			again()
		})
	}
}

func TestDriverOwnershipLockDanglingAlias(t *testing.T) {
	root := t.TempDir()
	target := filepath.Join(root, "missing", "state")
	alias := filepath.Join(root, "alias")
	if err := os.Symlink(filepath.Join("missing", "state"), alias); err != nil {
		t.Fatal(err)
	}
	first, err := driverLockName(alias)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(target, 0700); err != nil {
		t.Fatal(err)
	}
	second, err := driverLockName(target)
	if err != nil || first != second {
		t.Fatalf("lock name changed after alias target appeared: %q vs %q, %v", first, second, err)
	}
}

func TestDriverOwnershipLockRejectsUnsafeFiles(t *testing.T) {
	dir := t.TempDir()
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	verify := func() error { return nil }
	if err := os.WriteFile(filepath.Join(dir, "target"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("target", filepath.Join(dir, "alias")); err != nil {
		t.Fatal(err)
	}
	if err := os.Link(filepath.Join(dir, "target"), filepath.Join(dir, "hardlink")); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Mkfifo(filepath.Join(dir, "fifo"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(dir, "target"), 0666); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"alias", "hardlink", "fifo"} {
		if release, err := acquireDriverLock(root, name, verify); err == nil {
			release()
			t.Fatalf("accepted unsafe lock %s", name)
		}
	}
	if err := os.WriteFile(filepath.Join(dir, "writable"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(filepath.Join(dir, "writable"), 0666); err != nil {
		t.Fatal(err)
	}
	if release, err := acquireDriverLock(root, "writable", verify); err == nil {
		release()
		t.Fatal("accepted a lock writable by other users")
	}
	if os.Geteuid() == 0 {
		t.Log("skipping permission denial assertion for root")
		return
	}
	if err := os.Chmod(dir, 0500); err != nil {
		t.Fatal(err)
	}
	defer os.Chmod(dir, 0700)
	if release, err := acquireDriverLock(root, "denied", verify); !errors.Is(err, os.ErrPermission) {
		if release != nil {
			release()
		}
		t.Fatalf("expected permission failure, got %v", err)
	}
}

func TestDriverOwnershipLockSimultaneousCreation(t *testing.T) {
	if path := os.Getenv("AIV_TEST_CREATE_DRIVER_LOCK"); path != "" {
		reader := bufio.NewReader(os.Stdin)
		fmt.Println("ready")
		_, _ = reader.ReadString('\n')
		release, err := AcquireDriverOwnershipLock(path)
		if err != nil {
			t.Fatal(err)
		}
		fmt.Println("holding")
		_, _ = reader.ReadString('\n')
		release()
		return
	}
	path := filepath.Join(t.TempDir(), "namespace", "state")
	name, err := driverLockName(path)
	if err != nil {
		t.Fatal(err)
	}
	lockPath := filepath.Join(driverLockDirectory, name)
	if _, err := os.Stat(lockPath); !os.IsNotExist(err) {
		t.Fatalf("expected a fresh lock file: %v", err)
	}
	type child struct {
		command *exec.Cmd
		input   io.WriteCloser
		output  *bufio.Reader
	}
	start := func() child {
		ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
		t.Cleanup(cancel)
		cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestDriverOwnershipLockSimultaneousCreation$")
		cmd.Env = append(os.Environ(), "AIV_TEST_CREATE_DRIVER_LOCK="+path)
		in, err := cmd.StdinPipe()
		if err != nil {
			t.Fatal(err)
		}
		out, err := cmd.StdoutPipe()
		if err != nil {
			t.Fatal(err)
		}
		if err := cmd.Start(); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
		result := child{cmd, in, bufio.NewReader(out)}
		if line, err := result.output.ReadString('\n'); err != nil || line != "ready\n" {
			t.Fatalf("child not ready: %q, %v", line, err)
		}
		return result
	}
	processes := []child{start(), start()}
	holding := make(chan int, 2)
	for i, process := range processes {
		go func() {
			if line, _ := process.output.ReadString('\n'); line == "holding\n" {
				holding <- i
			}
		}()
	}
	for _, process := range processes {
		if _, err := fmt.Fprintln(process.input, "go"); err != nil {
			t.Fatal(err)
		}
	}
	wait := func() int {
		select {
		case index := <-holding:
			return index
		case <-time.After(10 * time.Second):
			t.Fatal("no child acquired lock")
			return -1
		}
	}
	first := wait()
	before, err := os.Stat(lockPath)
	if err != nil {
		t.Fatal(err)
	}
	fd, err := os.Open(lockPath)
	if err != nil {
		t.Fatal(err)
	}
	defer fd.Close()
	if err := syscall.Flock(int(fd.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); !errors.Is(err, syscall.EWOULDBLOCK) {
		t.Fatalf("child did not exclusively lock the file: %v", err)
	}
	if _, err := fmt.Fprintln(processes[first].input, "release"); err != nil {
		t.Fatal(err)
	}
	second := wait()
	if second == first {
		t.Fatal("same child reported both acquisitions")
	}
	if _, err := fmt.Fprintln(processes[second].input, "release"); err != nil {
		t.Fatal(err)
	}
	for _, process := range processes {
		if err := process.command.Wait(); err != nil {
			t.Fatal(err)
		}
	}
	after, err := os.Stat(lockPath)
	if err != nil || !os.SameFile(before, after) {
		t.Fatalf("lock file missing or replaced after release: %v", err)
	}
}

func TestStatePurgeProtectsDriverLockDirectory(t *testing.T) {
	target := NewState("/", "tmp")
	if err := target.VerifyPurgeTarget(); err == nil {
		t.Fatal("allowed purging the shared lock directory")
	}
	anchor, err := filepath.EvalSymlinks(driverLockDirectory)
	if err != nil {
		t.Fatal(err)
	}
	parent := NewState(filepath.Dir(anchor), filepath.Base(anchor))
	if err := parent.VerifyPurgeTarget(); err == nil {
		t.Fatal("allowed purging the canonical shared lock directory")
	}
}
