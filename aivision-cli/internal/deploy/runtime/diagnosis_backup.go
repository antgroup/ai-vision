package runtime

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
)

func (a *App) snapshotPath(r *migrationRun) string {
	return filepath.Join(a.State.StateDir, "diagnosis-"+r.ID+".tar.gz")
}

// The managed database image contains GNU tar and the same tools on seekdb
// and CE. Mount only the two retained containers' volumes, read-only. Do not
// put a database password in argv or require direct host access to Docker's
// private volume directory.
func (a *App) snapshotCommand(r *migrationRun, action string) *exec.Cmd {
	args := []string{"run", "--rm", "--pull=never", "--network", "none", "--read-only",
		"--volumes-from", r.Containers[databaseName] + ":ro", "--volumes-from", r.Containers[dataBackend] + ":ro",
		"--entrypoint", "/bin/sh"}
	var script string
	switch action {
	case "space":
		script = `test -x /usr/bin/curl && command -v gzip >/dev/null && command -v tar >/dev/null || exit 1; du -sk "$@"; df -Pk "$1" | tail -n 1`
	case "create":
		script = `exec tar --sparse --use-compress-program='gzip -1' -cpf - -- "$@"`
	case "compare":
		args = append(args, "-i")
		script = `exec tar -zdf -`
	}
	args = append(args, r.Images[databaseName], "-ec", "cd /; "+script, "snapshot")
	if a.Vars["OB_BACKEND"] == "seekdb" {
		args = append(args, "var/lib/seekdb")
	} else {
		args = append(args, "root/ob", "root/.obd/cluster")
	}
	args = append(args, "var/lib/signoz")
	return exec.CommandContext(a.Ctx, a.Docker.Bin, args...)
}

func availableKB(line string) (int64, error) {
	items := strings.Fields(line[strings.LastIndexByte(line, '\n')+1:])
	if len(items) < 6 {
		return 0, errors.New("cannot determine backup space")
	}
	return strconv.ParseInt(items[3], 10, 64)
}

func (a *App) checkBackupSpace(r *migrationRun) error {
	stats, err := a.snapshotCommand(r, "space").Output()
	if err != nil {
		return errors.New("cannot determine required cold backup size")
	}
	lines := strings.Split(strings.TrimSpace(string(stats)), "\n")
	if len(lines) < 3 {
		return errors.New("incomplete backup capacity report")
	}
	var used int64
	for _, entry := range lines[:len(lines)-1] {
		kb, _, _ := strings.Cut(entry, "\t")
		n, err := strconv.ParseInt(kb, 10, 54)
		if err != nil || n < 0 {
			return errors.New("invalid database size")
		}
		used += n
	}
	dbFree, err := availableKB(lines[len(lines)-1])
	if err != nil {
		return err
	}
	df, err := exec.CommandContext(a.Ctx, "df", "-Pk", a.State.StateDir).Output()
	if err != nil {
		return errors.New("cannot check state directory capacity")
	}
	hostFree, err := availableKB(strings.TrimSpace(string(df)))
	if err != nil {
		return err
	}
	// Plan for sparse archive overhead. Assume that the workdir and Docker
	// could share storage unless the operator demonstrates otherwise.
	backupKB := used + used/8 + 65536
	a.Log.Info("estimated backup=%d KiB, state volume available=%d KiB, database filesystem available=%d KiB", backupKB, hostFree, dbFree)
	return validateCapacity(backupKB, r.RequiredBytes, hostFree, dbFree)
}

func validateCapacity(backupKB, requiredBytes, hostFree, dbFree int64) error {
	extraKB := requiredBytes/1024 + 1
	if backupKB < 0 || requiredBytes < 0 || hostFree < backupKB || hostFree-backupKB < extraKB || dbFree < extraKB {
		return errors.New("insufficient free space for backup and diagnosis migration")
	}
	return nil
}

func (a *App) snapshotMigration(r *migrationRun) error {
	id := r.Containers[databaseName]
	st, err := a.inspectLifecycleState(a.Ctx, a.Vars["OB_CONTAINER"])
	if err != nil || st.ID != id {
		return errors.New("unexpected database container")
	}
	if st.Running {
		if err = a.recordDatabaseStop(id); err != nil {
			return err
		}
		entry, err := a.Docker.Run(a.Ctx, true, "inspect", "--format", "{{json .Config.Entrypoint}}", id)
		if err != nil {
			return errors.New("cannot inspect database lifecycle")
		}
		if a.Vars["OB_BACKEND"] == "seekdb" && entry == `["/usr/bin/seekdb"]` {
			err = a.stopNativeSeekdb(id)
		} else {
			_, err = a.Docker.Run(a.Ctx, true, "stop", "--time", "120", id)
		}
		if err != nil {
			return errors.New("cannot stop database for cold backup")
		}
	}
	st, err = a.inspectLifecycleState(a.Ctx, id)
	if err != nil || !databaseStoppedCleanly(st) {
		return errors.New("database did not shut down cleanly")
	}
	if err = a.clearDatabaseStop(); err != nil {
		return err
	}
	// A hard kill can strand a partial archive. Remove only this run's
	// temporary file while holding its lock and before checking space again.
	entries, err := os.ReadDir(a.State.StateDir)
	if err != nil {
		return err
	}
	for _, entry := range entries {
		if entry.Type().IsRegular() && strings.HasPrefix(entry.Name(), ".cold-"+r.ID+"-") {
			if err = os.Remove(filepath.Join(a.State.StateDir, entry.Name())); err != nil {
				return err
			}
		}
	}
	if err = a.checkBackupSpace(r); err != nil {
		return err
	}
	f, err := os.CreateTemp(a.State.StateDir, ".cold-"+r.ID+"-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	defer f.Close()
	hash := sha256.New()
	create := a.snapshotCommand(r, "create")
	create.Stdout = io.MultiWriter(f, hash)
	if err = create.Run(); err != nil {
		return fmt.Errorf("cannot archive managed storage: %w", err)
	}
	if err = f.Sync(); err != nil {
		return err
	}
	if _, err = f.Seek(0, io.SeekStart); err != nil {
		return err
	}
	compare := a.snapshotCommand(r, "compare")
	compare.Stdin = f
	if err = compare.Run(); err != nil {
		return errors.New("cold backup differs from source volumes")
	}
	if err = os.Rename(f.Name(), a.snapshotPath(r)); err != nil {
		return err
	}
	r.BackupSHA = fmt.Sprintf("%x", hash.Sum(nil))
	a.Log.Info("verified cold backup %s (retain with the private journal and old containers)", a.snapshotPath(r))
	return nil
}

func (a *App) verifySnapshot(r *migrationRun) error {
	info, err := os.Lstat(a.snapshotPath(r))
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 {
		return errors.New("missing or unprotected cold backup")
	}
	f, err := os.Open(a.snapshotPath(r))
	if err != nil {
		return errors.New("missing cold backup")
	}
	defer f.Close()
	hash := sha256.New()
	if _, err = io.Copy(hash, f); err != nil || fmt.Sprintf("%x", hash.Sum(nil)) != r.BackupSHA {
		return errors.New("cannot verify cold backup digest")
	}
	return nil
}
