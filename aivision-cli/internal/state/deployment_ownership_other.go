//go:build !unix

package state

import "fmt"

func AcquireDriverOwnershipLock(string) (func(), error) {
	return nil, fmt.Errorf("Docker/Compose deployment ownership locks require Unix file locking")
}
