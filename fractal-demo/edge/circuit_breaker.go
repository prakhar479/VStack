package main

import (
	"sync"
	"sync/atomic"
	"time"

	"github.com/shirou/gopsutil/v3/cpu"
)

const (
	CPUThreshold   = 0.85
	ErrorRateLimit = 0.30
	ErrorWindow    = 60 * time.Second
	RecoveryTime   = 30 * time.Second
	MinRequests    = 20
)

type CircuitBreaker struct {
	state     atomic.Value
	openSince time.Time
	errTimes  []time.Time
	reqTimes  []time.Time
	mu        sync.Mutex
	tel       *Telemetry
	nodeURL   string
}

func NewCircuitBreaker(tel *Telemetry, nodeURL string) *CircuitBreaker {
	cb := &CircuitBreaker{
		errTimes: make([]time.Time, 0, 64),
		reqTimes: make([]time.Time, 0, 256),
		tel:      tel,
		nodeURL:  nodeURL,
	}
	cb.state.Store("CLOSED")
	return cb
}

func (cb *CircuitBreaker) Start() {
	go func() {
		ticker := time.NewTicker(5 * time.Second)
		defer ticker.Stop()
		for range ticker.C {
			cpuPct, err := cpu.Percent(time.Second, false)
			avg := 0.0
			if err == nil && len(cpuPct) > 0 {
				avg = cpuPct[0] / 100.0
			}

			now := time.Now()
			cb.mu.Lock()
			cutoff := now.Add(-ErrorWindow)
			cb.errTimes = pruneTimes(cb.errTimes, cutoff)
			cb.reqTimes = pruneTimes(cb.reqTimes, cutoff)
			reqCount := len(cb.reqTimes)
			errCount := len(cb.errTimes)
			errRate := 0.0
			if reqCount >= MinRequests && reqCount > 0 {
				errRate = float64(errCount) / float64(reqCount)
			}
			cb.mu.Unlock()

			openForCPU := reqCount >= MinRequests && avg > CPUThreshold
			openForErrorRate := reqCount >= MinRequests && errRate > ErrorRateLimit

			if openForCPU || openForErrorRate {
				prev := cb.State()
				if prev != "OPEN" {
					cb.openSince = now
					cb.state.Store("OPEN")
					trigger := "error_rate"
					if openForCPU && !openForErrorRate {
						trigger = "cpu"
					}
					cb.tel.Post("circuit_state_change", map[string]any{
						"node_url":   cb.nodeURL,
						"from_state": prev,
						"to_state":   "OPEN",
						"trigger":    trigger,
					})
				}
			}
		}
	}()
}

func pruneTimes(ts []time.Time, cutoff time.Time) []time.Time {
	out := ts[:0]
	for _, t := range ts {
		if t.After(cutoff) {
			out = append(out, t)
		}
	}
	return out
}

func (cb *CircuitBreaker) State() string {
	v, ok := cb.state.Load().(string)
	if !ok {
		return "CLOSED"
	}
	return v
}

func (cb *CircuitBreaker) CheckRequest() string {
	s := cb.State()
	if s == "OPEN" && time.Since(cb.openSince) >= RecoveryTime {
		cb.state.Store("HALF_OPEN")
		cb.tel.Post("circuit_state_change", map[string]any{
			"node_url":   cb.nodeURL,
			"from_state": "OPEN",
			"to_state":   "HALF_OPEN",
			"trigger":    "timeout",
		})
		s = "HALF_OPEN"
	}

	cb.mu.Lock()
	cb.reqTimes = append(cb.reqTimes, time.Now())
	cb.mu.Unlock()
	return s
}

func (cb *CircuitBreaker) RecordResult(success bool) {
	cb.mu.Lock()
	if !success {
		cb.errTimes = append(cb.errTimes, time.Now())
	}
	cb.mu.Unlock()

	if cb.State() == "HALF_OPEN" {
		if success {
			cb.state.Store("CLOSED")
			cb.tel.Post("circuit_state_change", map[string]any{
				"node_url":   cb.nodeURL,
				"from_state": "HALF_OPEN",
				"to_state":   "CLOSED",
				"trigger":    "recovery",
			})
		} else {
			cb.state.Store("OPEN")
			cb.openSince = time.Now()
			cb.tel.Post("circuit_state_change", map[string]any{
				"node_url":   cb.nodeURL,
				"from_state": "HALF_OPEN",
				"to_state":   "OPEN",
				"trigger":    "failure_during_recovery",
			})
		}
	}
}
