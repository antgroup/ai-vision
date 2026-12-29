package boundedotlphttpexporter

import (
	"context"
	"errors"
	"net/http"
	"strconv"
	"time"
)

const (
	sendWindowFlag  = "SIGNOZ_AIVISION_TRACE_SEND_WINDOW_ENABLED"
	smallW1Bytes    = 64 << 10
	softQueueAge    = time.Second
	maxQueueAge     = 2 * softQueueAge
	feedbackSilence = 75 * time.Millisecond
)

func windowEnabled(w1, schedule bool) (bool, error) {
	enabled, err := retrySetting(sendWindowFlag)
	if err != nil {
		return false, err
	}
	if enabled && (!w1 || !schedule) {
		return false, errors.New(sendWindowFlag + " requires W1 and per-Trace retry isolation")
	}
	return enabled, nil
}

// All fields are protected by retryQueue.mu. Only the transport window
// grows. Keep one retry, the original direct reserve and the same admission
// budget across both fresh FIFOs. The server still classifies each body.
type sendWindow struct {
	limit, ceiling         int
	gap                    time.Duration
	next, cool, last       time.Time
	previousAck, latestAck time.Time
	bulk                   []*envelope
	bulkBusy               bool
	bulkRetries            retryHeap
}

func (w *sendWindow) reset() {
	w.limit = 2
	w.gap = 0
	w.next = time.Time{}
}

type feedbackKey struct{}
type feedback struct {
	status           int
	elapsed, service time.Duration
}

func (f *feedback) observe(res *http.Response, elapsed time.Duration) {
	f.elapsed = elapsed
	if res == nil {
		return
	}
	f.status = res.StatusCode
	const key = "X-Signoz-W1-Service-Us"
	if res.StatusCode == http.StatusOK && len(res.Header.Values(key)) == 1 {
		us, err := strconv.ParseInt(res.Header.Get(key), 10, 64)
		if err == nil && us > 0 && us <= elapsed.Microseconds() {
			f.service = time.Duration(us) * time.Microsecond
		}
	}
}

// Measure path delay separately from receiver work. Never infer spare
// capacity from a slow database, a missing response or a gated Trace.
func (w *sendWindow) update(now time.Time, f feedback, ok bool) {
	if f.status == http.StatusTooManyRequests || f.status == 0 {
		w.reset()
		w.cool = now.Add(time.Second)
		w.gap = 25 * time.Millisecond
		w.next = now.Add(w.gap)
		return
	}
	// Retry-After belongs to this envelope. A concurrent completion must
	// not remove pacing during overload recovery.
	if f.status == http.StatusServiceUnavailable || now.Before(w.cool) {
		return
	}
	if !ok || f.service == 0 {
		w.reset()
		return
	}
	if f.elapsed-f.service < 40*time.Millisecond {
		w.reset()
		return
	}
	// A slow success still releases a database slot. Closing both extra
	// transport slots for a full second can spuriously trip the age gate
	// even when the receiver never rejects work. Hold growth for one trip
	// and spread starts instead. A cold or expired window cannot grow here.
	if f.service >= 50*time.Millisecond {
		w.limit = min(w.limit, 3)
		if f.service >= 100*time.Millisecond {
			w.limit = 2
		}
		w.cool = now.Add(min(f.elapsed, 250*time.Millisecond))
		w.gap = 35 * time.Millisecond
		return
	}
	w.last = now
	if w.ceiling == 2 {
		w.reset()
		return
	}
	w.limit = min(w.limit+1, w.ceiling)
	w.gap = max(20*time.Millisecond, min(30*time.Millisecond, f.service))
}

func (q *retryQueue) sendOnce(ctx context.Context, raw []byte, small, first bool) error {
	if q.window == nil || !small {
		return q.send(ctx, raw)
	}
	var f feedback
	err := q.send(context.WithValue(ctx, feedbackKey{}, &f), raw)
	q.mu.Lock()
	now := time.Now()
	if first && err == nil && f.service > 0 {
		q.window.previousAck, q.window.latestAck = q.window.latestAck, now
	}
	q.window.update(now, f, err == nil)
	q.mu.Unlock()
	return err
}

func (w *sendWindow) stale(now time.Time, bulk bool, fresh []*envelope) bool {
	if bulk {
		fresh = w.bulk
	}
	if len(fresh) == 0 {
		return false
	}
	age := now.Sub(fresh[0].admitted)
	if age < softQueueAge {
		return false
	}
	// Avoid mistaking a draining transient for an outage. Only confirmed
	// ordinary first attempts count. No new queue or blocked caller.
	return bulk || age >= maxQueueAge || now.Sub(w.latestAck) > 250*time.Millisecond || now.Sub(w.previousAck) > 500*time.Millisecond
}

// Extra in-flight permits require recent evidence. A gap longer than
// one and a half 50 ms release intervals closes speculative dispatch
// even before a slow response or 429 returns.
func (w *sendWindow) available(now time.Time) int {
	if now.Sub(w.last) > feedbackSilence {
		return 2
	}
	return w.limit
}

func (w *sendWindow) dispatch(now time.Time, bulk bool) {
	w.next = now.Add(w.gap)
	if bulk {
		w.bulkBusy = true
	}
}
