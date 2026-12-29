package boundedotlphttpexporter

import (
	"container/heap"
	"context"
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/cenkalti/backoff/v4"
	"go.opentelemetry.io/collector/component"
	"go.opentelemetry.io/collector/config/configretry"
	"go.opentelemetry.io/collector/consumer/consumererror"
	"go.opentelemetry.io/collector/exporter"
	"go.opentelemetry.io/collector/exporter/otlphttpexporter"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"
	"go.uber.org/zap"
)

// One budget per signal for all admitted envelopes, including in-flight HTTP
// requests and delayed retries. Retain immutable protobuf, never the incoming
// pdata graph or the receiver context (which can own a complete input batch).
const retryQueueBytes = 96 << 20

var errQueueFull = errors.New("bounded OTLP retry queue is full")
var errFirstAttempt = errors.New("bounded OTLP first attempt was not acknowledged")
var errQueueClosed = errors.New("bounded OTLP retry queue is not accepting data")

type envelope struct {
	raw                     []byte
	items                   int
	parent                  trace.SpanContext
	due, deadline, admitted time.Time
	bulk                    bool
	policy                  *backoff.ExponentialBackOff
}

type retryHeap []*envelope

func (h retryHeap) Len() int           { return len(h) }
func (h retryHeap) Less(i, j int) bool { return h[i].due.Before(h[j].due) }
func (h retryHeap) Swap(i, j int)      { h[i], h[j] = h[j], h[i] }
func (h *retryHeap) Push(item any)     { *h = append(*h, item.(*envelope)) }
func (h *retryHeap) Pop() any {
	old := *h
	last := len(old) - 1
	item := old[last]
	old[last] = nil
	*h = old[:last]
	return item
}

// One worker pool and one wakeup timer. A delayed envelope owns its original
// admission until terminal completion. Rescheduling never needs a free slot.
type retryQueue struct {
	next                          component.Component
	send                          func(context.Context, []byte) error
	logger                        *zap.Logger
	retry                         configretry.BackOffConfig
	consumers, capacity, maxBytes int
	active                        context.Context
	cancel                        context.CancelFunc

	mu                        sync.Mutex
	ready                     *sync.Cond
	timer                     *time.Timer
	fresh                     []*envelope
	delayed                   retryHeap
	window                    *sendWindow
	retrying, count, bytes    int
	busy, direct, directBytes int
	started, closing          bool
	workers                   sync.WaitGroup
	stop                      sync.Once
	shutdownErr               error
	instrumentErr             error

	outstanding, stored metric.Int64UpDownCounter
	outcomes            metric.Int64Counter
	signal              attribute.KeyValue
}

func newRetryQueue(set exporter.CreateSettings, cfg *otlphttpexporter.Config, signal string, next component.Component, send func(context.Context, []byte) error) *retryQueue {
	q := &retryQueue{
		next: next, send: send, logger: set.Logger.With(zap.String("signal", signal)),
		retry: cfg.RetryConfig, consumers: cfg.QueueConfig.NumConsumers, capacity: cfg.QueueConfig.QueueSize,
		maxBytes: retryQueueBytes, signal: attribute.String("signal", signal),
	}
	q.ready = sync.NewCond(&q.mu)
	q.active, q.cancel = context.WithCancel(context.Background())
	meter := set.MeterProvider.Meter("aivision/collector")
	var sizeErr, bytesErr, outcomeErr error
	q.outstanding, sizeErr = meter.Int64UpDownCounter("aivision.exporter.outstanding_batches")
	q.stored, bytesErr = meter.Int64UpDownCounter("aivision.exporter.outstanding_bytes")
	q.outcomes, outcomeErr = meter.Int64Counter("aivision.exporter.delivery_items")
	q.instrumentErr = errors.Join(sizeErr, bytesErr, outcomeErr)
	return q
}

func (q *retryQueue) Start(ctx context.Context, host component.Host) error {
	if q.instrumentErr != nil {
		return q.instrumentErr
	}
	if err := q.next.Start(ctx, host); err != nil {
		return err
	}
	q.mu.Lock()
	defer q.mu.Unlock()
	q.started = true
	workers := q.consumers
	if q.window != nil {
		workers = q.window.ceiling
	}
	for range workers {
		q.workers.Go(q.worker)
	}
	return nil
}

func (q *retryQueue) record(outcome string, items int) {
	q.outcomes.Add(context.Background(), int64(items), metric.WithAttributes(q.signal, attribute.String("outcome", outcome)))
}

func (q *retryQueue) adjust(count, bytes int) {
	q.count += count
	q.bytes += bytes
	opts := metric.WithAttributes(q.signal)
	q.outstanding.Add(context.Background(), int64(count), opts)
	q.stored.Add(context.Background(), int64(bytes), opts)
	if q.closing && q.count == 0 {
		q.ready.Broadcast()
	}
}

func (q *retryQueue) offer(ctx context.Context, items, size int, encode func() ([]byte, error)) error {
	if size < 0 || size > q.maxBytes {
		q.record("oversized", items)
		return consumererror.NewPermanent(errors.New("OTLP envelope exceeds retry queue byte budget"))
	}
	q.mu.Lock()
	if !q.started || q.closing {
		q.mu.Unlock()
		return errQueueClosed
	}
	bulk := q.window != nil && (items != 1 || size > smallW1Bytes)
	if q.window != nil && q.window.stale(time.Now(), bulk, q.fresh) {
		q.mu.Unlock()
		q.record("backpressure", items)
		return errQueueFull
	}
	if q.count >= q.capacity || size > q.maxBytes-q.bytes {
		q.mu.Unlock()
		q.record("rejected", items)
		return errQueueFull
	}
	// Bound asynchronous admissions *before* the first HTTP response. An
	// entire burst can return 429 after admission; waiting to observe that
	// response would allow every reserved slot to become a delayed retry.
	reserve := min(1+(q.capacity-1)/16, q.consumers/2)
	if q.capacity > 1 && (q.count-q.direct >= q.capacity-reserve ||
		size > q.maxBytes-q.maxBytes/16-(q.bytes-q.directBytes)) {
		if q.direct >= reserve || q.busy >= q.consumers || (q.window != nil && (bulk || time.Now().Before(q.window.next))) {
			q.mu.Unlock()
			q.record("rejected", items)
			return errQueueFull
		}
		// Borrow a worker permit in the caller. No second pool, waiting
		// queue or retry is allowed for these unacknowledged first attempts.
		q.adjust(1, size)
		q.busy++
		if q.window != nil {
			q.window.dispatch(time.Now(), false)
		}
		q.direct++
		q.directBytes += size
		q.workers.Add(1)
		q.mu.Unlock()
		return q.firstAttempt(ctx, items, size, encode)
	}
	q.adjust(1, size)
	q.mu.Unlock()

	// Reserve before allocating, but never serialize under the dispatcher lock.
	raw, err := encode()
	q.mu.Lock()
	defer q.mu.Unlock()
	if err != nil || len(raw) != size || q.active.Err() != nil {
		q.adjust(-1, -size)
		if err != nil {
			return consumererror.NewPermanent(err)
		}
		if q.active.Err() != nil {
			return errQueueClosed
		}
		return consumererror.NewPermanent(errors.New("OTLP envelope size changed during admission"))
	}
	item := &envelope{raw: raw, items: items, parent: trace.SpanContextFromContext(ctx), bulk: bulk}
	if q.window != nil {
		item.admitted = time.Now()
	}
	if bulk {
		q.window.bulk = append(q.window.bulk, item)
	} else {
		q.fresh = append(q.fresh, item)
	}
	q.ready.Signal()
	return nil
}

// A synchronous overflow offer has not been accepted yet. Wire errors can
// carry a downstream gRPC status and sensitive details. Return a sanitized
// retryable error so the public receiver reports 503 / Unavailable.
func (q *retryQueue) firstAttempt(caller context.Context, items, size int, encode func() ([]byte, error)) error {
	defer q.workers.Done()
	defer func() {
		q.mu.Lock()
		q.busy--
		q.direct--
		q.directBytes -= size
		q.adjust(-1, -size)
		q.ready.Signal()
		q.mu.Unlock()
	}()

	ctx, cancel := context.WithTimeout(q.active, q.retry.MaxElapsedTime)
	defer cancel()
	stop := context.AfterFunc(caller, cancel)
	defer stop()
	if caller.Err() != nil || ctx.Err() != nil {
		q.record("rejected", items)
		return errFirstAttempt
	}
	raw, err := encode()
	if err != nil || len(raw) != size {
		q.record("permanent", items)
		return consumererror.NewPermanent(errors.New("OTLP envelope serialization failed"))
	}
	ctx = trace.ContextWithSpanContext(ctx, trace.SpanContextFromContext(caller))
	q.record("synchronous", items)
	err = q.sendOnce(ctx, raw, true, false)
	if err == nil {
		q.record("acknowledged", items)
		return nil
	}
	if consumererror.IsPermanent(err) {
		q.record("permanent", items)
		return consumererror.NewPermanent(errors.New("OTLP envelope permanently rejected"))
	}
	q.record("rejected", items)
	return errFirstAttempt
}

// Always reserve one first-attempt slot. Other workers prefer due retries,
// so continuous fresh traffic cannot starve an admitted retry either.
func (q *retryQueue) take() *envelope {
	q.mu.Lock()
	defer q.mu.Unlock()
	for q.active.Err() == nil && (!q.closing || q.count > 0) {
		now := time.Now()
		w := q.window
		limit := q.consumers
		if w != nil {
			if w.limit > 2 && now.Sub(w.last) > time.Second {
				w.reset()
			}
			limit = w.available(now)
		}
		if q.busy >= limit {
			q.ready.Wait()
			continue
		}
		if w != nil && now.Before(w.next) {
			q.wakeAfter(w.next.Sub(now))
			q.ready.Wait()
			continue
		}
		// Never let a blocked bulk retry hide an eligible ordinary retry.
		retries := &q.delayed
		if w != nil && !w.bulkBusy && len(w.bulkRetries) > 0 && (len(q.delayed) == 0 || w.bulkRetries[0].due.Before(q.delayed[0].due)) {
			retries = &w.bulkRetries
		}
		if len(*retries) > 0 && q.retrying < q.consumers-1 {
			head := (*retries)[0]
			if wait := head.due.Sub(now); wait > 0 {
				q.wakeAfter(wait)
			} else {
				q.retrying++
				q.busy++
				if w != nil {
					w.dispatch(now, head.bulk)
				}
				return heap.Pop(retries).(*envelope)
			}
		}
		fifo := &q.fresh
		if w != nil && !w.bulkBusy && len(w.bulk) > 0 && (len(q.fresh) == 0 || w.bulk[0].admitted.Before(q.fresh[0].admitted)) {
			fifo = &w.bulk
		}
		if len(*fifo) > 0 {
			q.busy++
			item := (*fifo)[0]
			(*fifo)[0] = nil
			*fifo = (*fifo)[1:]
			if w != nil {
				w.dispatch(now, item.bulk)
			}
			return item
		}
		q.ready.Wait()
	}
	return nil
}

// Pacing and retry eligibility share one wakeup. Always recheck under mu.
func (q *retryQueue) wakeAfter(wait time.Duration) {
	if q.timer == nil {
		q.timer = time.AfterFunc(wait, func() { q.mu.Lock(); q.ready.Broadcast(); q.mu.Unlock() })
	} else {
		q.timer.Reset(wait)
	}
}

func (q *retryQueue) worker() {
	for {
		item := q.take()
		if item == nil {
			return
		}
		retrying := item.policy != nil
		result := q.attempt(item)
		q.mu.Lock()
		q.busy--
		if item.bulk {
			q.window.bulkBusy = false
		}
		if q.window != nil {
			q.ready.Broadcast()
		}
		if retrying {
			q.retrying--
		}
		if result == "retry" && q.active.Err() == nil {
			if item.bulk {
				heap.Push(&q.window.bulkRetries, item)
			} else {
				heap.Push(&q.delayed, item)
			}
			// Reevaluate the next due time even if all other workers are idle.
			q.ready.Signal()
		} else {
			if result == "retry" {
				result = "shutdown"
			}
			q.adjust(-1, -len(item.raw))
		}
		q.mu.Unlock()
		q.record(result, item.items)
		if result != "retry" && result != "acknowledged" {
			q.logger.Error("OTLP delivery ended without acknowledgment", zap.String("reason", result), zap.Int("items", item.items))
		}
	}
}

func (q *retryQueue) attempt(item *envelope) string {
	first := item.policy == nil
	if first {
		item.deadline = time.Now().Add(q.retry.MaxElapsedTime)
		item.policy = backoff.NewExponentialBackOff(
			backoff.WithInitialInterval(q.retry.InitialInterval),
			backoff.WithMaxInterval(q.retry.MaxInterval),
			backoff.WithRandomizationFactor(q.retry.RandomizationFactor),
			backoff.WithMultiplier(q.retry.Multiplier),
			backoff.WithMaxElapsedTime(q.retry.MaxElapsedTime),
		)
	}
	ctx, cancel := context.WithDeadline(q.active, item.deadline)
	defer cancel()
	if ctx.Err() != nil {
		return "expired"
	}
	var until time.Time
	ctx = trace.ContextWithSpanContext(ctx, item.parent)
	ctx = context.WithValue(ctx, retryAfterKey{}, &until)
	err := q.sendOnce(ctx, item.raw, !item.bulk, first)
	if err == nil {
		return "acknowledged"
	}
	if q.active.Err() != nil {
		return "shutdown"
	}
	if consumererror.IsPermanent(err) {
		return "permanent"
	}
	wait := item.policy.NextBackOff()
	if wait == backoff.Stop {
		return "expired"
	}
	item.due = time.Now().Add(wait)
	if item.due.Before(until) {
		item.due = until
	}
	if !item.due.Before(item.deadline) {
		return "expired"
	}
	return "retry"
}

func (q *retryQueue) Shutdown(ctx context.Context) error {
	q.stop.Do(func() {
		q.mu.Lock()
		q.closing = true
		q.ready.Broadcast()
		q.mu.Unlock()

		// Honor pending Retry-After deadlines while draining. Even an unbounded
		// Collector shutdown has a hard limit. Never initiate an early retry.
		drain, stop := context.WithTimeout(ctx, 30*time.Second)
		defer stop()
		cancelDrain := context.AfterFunc(drain, func() {
			q.mu.Lock()
			defer q.mu.Unlock()
			if q.count > 0 {
				q.shutdownErr = fmt.Errorf("OTLP shutdown with %d unacknowledged batches: %w", q.count, drain.Err())
				q.cancel()
				q.ready.Broadcast()
			}
		})
		q.workers.Wait()
		cancelDrain()
		q.mu.Lock()
		if q.timer != nil {
			q.timer.Stop()
		}
		queues := [][]*envelope{q.fresh, q.delayed}
		if q.window != nil {
			queues = append(queues, q.window.bulk, q.window.bulkRetries)
			q.window.bulk, q.window.bulkRetries = nil, nil
		}
		for _, pending := range queues {
			for _, item := range pending {
				q.adjust(-1, -len(item.raw))
				q.record("shutdown", item.items)
			}
		}
		q.fresh, q.delayed = nil, nil
		q.cancel()
		q.mu.Unlock()
		q.shutdownErr = errors.Join(q.shutdownErr, q.next.Shutdown(ctx))
	})
	return q.shutdownErr
}
