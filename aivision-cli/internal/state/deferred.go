package state

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
)

// DeferredStateFile is also used to distinguish Docker from Compose ownership.
const DeferredStateFile = "deferred.json"

type DatabasePhase string

const (
	DBConfigRequired DatabasePhase = "DB_CONFIG_REQUIRED"
	DBInitializing   DatabasePhase = "DB_INITIALIZING"
	DBInitFailed     DatabasePhase = "DB_INIT_FAILED"
	DBInitialized    DatabasePhase = "DB_INITIALIZED"
	ServicesStarting DatabasePhase = "SERVICES_STARTING"
	DeploymentReady  DatabasePhase = "READY"
)

type DatabaseTarget struct {
	Host   string `json:"host"`
	Port   string `json:"port"`
	Tenant string `json:"tenant"`
}

type DeferredDeployment struct {
	BlueprintSourceRoot string                 `json:"blueprint_source_root"`
	BlueprintHash       string                 `json:"blueprint_hash"`
	Failure             *InitializationFailure `json:"failure,omitempty"`
	Version             int                    `json:"version"`
	ID                  string                 `json:"id"`
	Phase               DatabasePhase          `json:"phase"`
	Target              *DatabaseTarget        `json:"target,omitempty"`
	User                string                 `json:"user,omitempty"`
	OrgID               string                 `json:"org_id,omitempty"`
	Overrides           map[string]string      `json:"overrides,omitempty"`
}

type InitializationFailure struct {
	Stage            string `json:"stage"`
	Revision         string `json:"revision,omitempty"`
	Category         string `json:"category"`
	ManualInspection bool   `json:"manual_inspection"`
}

func (d *DeferredDeployment) DatabaseInitialized() bool {
	return d.Phase == DBInitialized || d.Phase == ServicesStarting || d.Phase == DeploymentReady
}

func (s *State) LoadDeferred() (*DeferredDeployment, error) {
	path := filepath.Join(s.StateDir, DeferredStateFile)
	info, err := os.Lstat(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, fmt.Errorf("read deferred deployment state: %w", err)
	}
	if !info.Mode().IsRegular() || info.Mode().Perm() != 0o600 {
		return nil, fmt.Errorf("deferred deployment state must be a regular file with mode 0600")
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read deferred deployment state: %w", err)
	}
	var deployment DeferredDeployment
	if err := json.Unmarshal(b, &deployment); err != nil {
		return nil, fmt.Errorf("invalid deferred deployment state")
	}
	switch deployment.Phase {
	case DBConfigRequired, DBInitializing, DBInitFailed, DBInitialized, ServicesStarting, DeploymentReady:
	default:
		return nil, fmt.Errorf("unknown deferred deployment phase")
	}
	if deployment.Version != 1 || deployment.ID == "" ||
		(deployment.Phase == DBInitializing && deployment.Target == nil) ||
		(deployment.DatabaseInitialized() && (deployment.Target == nil || deployment.OrgID == "" || deployment.User == "")) {
		return nil, fmt.Errorf("incomplete or unsupported deferred deployment state")
	}
	return &deployment, nil
}

func (s *State) SaveDeferred(deployment *DeferredDeployment) error {
	return WritePrivateJSON(s.StateDir, DeferredStateFile, deployment)
}

// Separate the base installation secrets from the successful database credential.
// Failed attempts never write their submitted password.
func (s *State) DeferredSecrets(connection bool) (map[string]string, error) {
	dir := filepath.Join(s.StateDir, "secrets")
	name := "installation.json"
	if connection {
		name = "database.json"
	}
	path := filepath.Join(dir, name)
	info, err := os.Lstat(path)
	if err != nil {
		return nil, fmt.Errorf("inspect deferred deployment secrets: %w", err)
	}
	if !info.Mode().IsRegular() || info.Mode().Perm() != 0o600 {
		return nil, fmt.Errorf("deferred deployment secret file must have mode 0600")
	}
	parent, err := os.Lstat(dir)
	if err != nil || !parent.IsDir() || parent.Mode().Perm() != 0o700 {
		return nil, fmt.Errorf("deferred deployment secret directory must have mode 0700")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read deferred deployment secrets: %w", err)
	}
	var secrets map[string]string
	if err := json.Unmarshal(raw, &secrets); err != nil || secrets == nil {
		return nil, fmt.Errorf("invalid deferred deployment secrets")
	}
	return secrets, nil
}

func (s *State) SaveDeferredSecrets(values map[string]string, connection bool) error {
	dir := filepath.Join(s.StateDir, "secrets")
	if err := os.Mkdir(dir, 0o700); err != nil && !errors.Is(err, os.ErrExist) {
		return err
	}
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() || info.Mode().Perm() != 0o700 {
		return fmt.Errorf("deferred deployment secret directory must have mode 0700")
	}
	name := "installation.json"
	if connection {
		name = "database.json"
	}
	return WritePrivateJSON(dir, name, values)
}

// WritePrivateJSON atomically replaces a private record under the caller's
// deployment lock and syncs the file and directory before returning.
func WritePrivateJSON(dir, name string, value any) error {
	data, err := json.MarshalIndent(value, "", "  ")
	if err != nil {
		return err
	}
	// The caller holds the deployment lock. Remove temporary files left by
	// an interrupted write without touching the last committed record.
	files, err := filepath.Glob(filepath.Join(dir, "."+name+".tmp-*"))
	if err != nil {
		return err
	}
	for _, file := range files {
		if err := os.Remove(file); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
	}
	f, err := os.CreateTemp(dir, "."+name+".tmp-")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	_, writeErr := f.Write(data)
	if writeErr == nil {
		writeErr = f.Sync()
	}
	if err := errors.Join(writeErr, f.Close()); err != nil {
		return err
	}
	if err := os.Rename(f.Name(), filepath.Join(dir, name)); err != nil {
		return err
	}
	directory, err := os.Open(dir)
	if err != nil {
		return err
	}
	defer directory.Close()
	return directory.Sync()
}

// InspectDeploymentLock participates in an established deployment lock without
// creating lock files in old (v0.7.1) workdirs during a read-only inspection.
// A nil release function means the caller must acquire a new deployment
// lock before applying, then revalidate under the driver ownership lock.
func (s *State) InspectDeploymentLock() (func(), error) {
	path := filepath.Join(s.Workdir, ".aivision-deployment-locks", namespaceKey(s.Namespace)+".lock")
	if _, err := os.Lstat(path); errors.Is(err, os.ErrNotExist) {
		return nil, nil
	} else if err != nil {
		return nil, err
	}
	return s.AcquireDeploymentLock()
}

// AcquireDeploymentLock serializes a deployment's CLI mutations. This lock
// lives outside the namespace's purgeable directory.
func (s *State) AcquireDeploymentLock() (func(), error) {
	if err := os.MkdirAll(s.Workdir, 0o755); err != nil {
		return nil, err
	}
	work, err := os.OpenRoot(s.Workdir)
	if err != nil {
		return nil, err
	}
	root, err := openRecordDirectory(work, ".aivision-deployment-locks", true)
	if err != nil {
		_ = work.Close()
		return nil, err
	}
	store := &recordStore{root: root, work: work}
	release, err := acquireRecordLock(store, namespaceKey(s.Namespace)+".lock")
	if err != nil {
		_ = store.Close()
		return nil, fmt.Errorf("lock deployment %s: %w", s.Namespace, err)
	}
	return func() {
		release()
		_ = store.Close()
	}, nil
}
