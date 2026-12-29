package main

import (
	"bytes"
	"context"
	"errors"
	"testing"
	"time"

	"github.com/open-telemetry/opentelemetry-collector-contrib/extension/storage/filestorage"
	"github.com/stretchr/testify/require"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/component/componenttest"
	"go.opentelemetry.io/collector/config/configretry"
	"go.opentelemetry.io/collector/consumer"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/exporterhelper"
	"go.opentelemetry.io/collector/extension"
	"go.opentelemetry.io/collector/pdata/ptrace"
	"go.uber.org/zap"
	"go.uber.org/zap/zapcore"
)

type queueHost struct {
	component.Host
	extensions map[component.ID]component.Component
}

func (h queueHost) GetExtensions() map[component.ID]component.Component { return h.extensions }

func TestQueueShutdownAccounting(t *testing.T) {
	for _, tc := range []struct {
		name                  string
		persistent, permanent bool
	}{
		{"memory shutdown", false, false},
		{"persistent shutdown", true, false},
		{"persistent rejection", true, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx := context.Background()
			var logs bytes.Buffer
			telemetry := componenttest.NewNopTelemetrySettings()
			telemetry.Logger = zap.New(zapcore.NewCore(zapcore.NewJSONEncoder(zap.NewProductionEncoderConfig()),
				zapcore.Lock(zapcore.AddSync(&logs)), zap.InfoLevel))
			host := queueHost{Host: componenttest.NewNopHost()}
			q := exporterhelper.NewDefaultQueueSettings()
			q.NumConsumers = 1
			if tc.persistent {
				id := component.NewID(component.MustNewType("file_storage"))
				factories, err := components()
				require.NoError(t, err)
				f := factories.Extensions[id.Type()]
				require.NotNil(t, f)
				cfg := f.CreateDefaultConfig().(*filestorage.Config)
				cfg.Directory, cfg.FSync = t.TempDir(), true
				store, err := f.CreateExtension(ctx, extension.CreateSettings{ID: id, TelemetrySettings: telemetry}, cfg)
				require.NoError(t, err)
				require.NoError(t, store.Start(ctx, host))
				defer func() { require.NoError(t, store.Shutdown(ctx)) }()
				host.extensions = map[component.ID]component.Component{id: store}
				q.StorageID = &id
			}
			start := func(push consumer.ConsumeTracesFunc) exporter.Traces {
				retry := configretry.NewDefaultBackOffConfig()
				retry.MaxElapsedTime = 0
				set := exporter.CreateSettings{ID: component.NewID(component.MustNewType("otlphttp")), TelemetrySettings: telemetry}
				e, err := exporterhelper.NewTracesExporter(ctx, set, &q, push,
					exporterhelper.WithRetry(retry), exporterhelper.WithQueue(q))
				require.NoError(t, err)
				require.NoError(t, e.Start(ctx, host))
				return e
			}
			attempted := make(chan struct{}, 1)
			e := start(func(context.Context, ptrace.Traces) error {
				select {
				case attempted <- struct{}{}:
				default:
				}
				err := errors.New("unavailable")
				if tc.permanent {
					return consumererror.NewPermanent(err)
				}
				return err
			})
			td := ptrace.NewTraces()
			spans := td.ResourceSpans().AppendEmpty().ScopeSpans().AppendEmpty().Spans()
			spans.AppendEmpty()
			spans.AppendEmpty()
			require.NoError(t, e.ConsumeTraces(ctx, td))
			select {
			case <-attempted:
			case <-time.After(5 * time.Second):
				e.Shutdown(ctx)
				t.Fatal("no export attempt")
			}
			require.NoError(t, e.Shutdown(ctx))
			if !tc.persistent || tc.permanent {
				require.Contains(t, logs.String(), `"dropped_items":2`)
				require.NotContains(t, logs.String(), "retained_items")
				return
			}
			require.Contains(t, logs.String(), `"retained_items":2`)
			require.NotContains(t, logs.String(), "dropped_items")
			replayed := make(chan int, 1)
			restarted := start(func(_ context.Context, td ptrace.Traces) error {
				replayed <- td.SpanCount()
				return nil
			})
			defer func() { require.NoError(t, restarted.Shutdown(ctx)) }()
			select {
			case count := <-replayed:
				require.Equal(t, 2, count)
			case <-time.After(5 * time.Second):
				t.Fatal("retained batch was not replayed")
			}
		})
	}
}
