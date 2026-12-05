/*
 * Alipay.com Inc.
 * Copyright (c) 2004 All Rights Reserved.
 */

package spaceauthprocessor

import (
	"errors"
	"net/url"

	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/config/configopaque"
)

// Config for the spaceauth processor.
type Config struct {
	// RequireClaims, when true (the default), rejects a batch that carries no
	// authenticated ingest identity, so telemetry can never land in storage
	// unattributed to an authoritative space. In the aivision topology the OTLP
	// receiver already rejects unauthenticated writes at the aivisionauth layer,
	// so this rarely fires; it is a second gate for when the processor is reused
	// behind a receiver that does not authenticate.
	RequireClaims bool `mapstructure:"require_claims"`
	// TraceDeletionGateEndpoint is the optional internal storage check that
	// rejects new writes before they enter the Collector's asynchronous queue.
	TraceDeletionGateEndpoint      string              `mapstructure:"trace_deletion_gate_endpoint"`
	TraceDeletionGateKey           configopaque.String `mapstructure:"trace_deletion_gate_key"`
	TraceDeletionGateRequiresEpoch bool                `mapstructure:"trace_deletion_gate_requires_epoch"`
}

var _ component.Config = (*Config)(nil)

func (cfg *Config) Validate() error {
	if cfg.TraceDeletionGateEndpoint == "" {
		return nil
	}
	u, err := url.Parse(cfg.TraceDeletionGateEndpoint)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" ||
		u.User != nil || u.RawQuery != "" || u.Fragment != "" || cfg.TraceDeletionGateKey == "" {
		return errors.New("spaceauth: trace deletion gate requires an HTTP(S) endpoint and internal ingest key")
	}
	return nil
}

// errNoClaims is returned by the processors when RequireClaims is set and the
// request carried no verified identity, so the batch never lands unattributed.
var errNoClaims = errors.New("spaceauth: no authenticated ingest claims on request")
