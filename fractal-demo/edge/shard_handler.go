package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/go-chi/chi/v5"
)

func PutShardHandler(store *ShardStore, cb *CircuitBreaker, tel *Telemetry) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if cb.CheckRequest() == "OPEN" {
			w.WriteHeader(http.StatusTooManyRequests)
			_ = json.NewEncoder(w).Encode(map[string]string{"error": "circuit_open"})
			return
		}

		start := time.Now()
		shardID := chi.URLParam(r, "shard_id")
		body, err := io.ReadAll(r.Body)
		if err != nil {
			cb.RecordResult(false)
			w.WriteHeader(http.StatusInternalServerError)
			_ = json.NewEncoder(w).Encode(map[string]string{"error": "read_body_failed"})
			return
		}

		expectedHash := r.Header.Get("X-Shard-Hash")
		digest := sha256.Sum256(body)
		computed := hex.EncodeToString(digest[:])
		if expectedHash == "" || computed != expectedHash {
			cb.RecordResult(true)
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]string{
				"error":    "hash_mismatch",
				"expected": expectedHash,
				"got":      computed,
			})
			return
		}

		if err := store.Write(shardID, body); err != nil {
			cb.RecordResult(false)
			tel.Post("shard_put_error", map[string]any{
				"shard_id": shardID,
				"detail":   err.Error(),
			})
			w.WriteHeader(http.StatusInternalServerError)
			_ = json.NewEncoder(w).Encode(map[string]string{"error": "write_failed", "detail": err.Error()})
			return
		}

		cb.RecordResult(true)
		tel.Post("shard_put", map[string]any{
			"shard_id":    shardID,
			"bytes":       len(body),
			"duration_ms": time.Since(start).Milliseconds(),
		})
		w.WriteHeader(http.StatusCreated)
	}
}

func GetShardHandler(store *ShardStore, cb *CircuitBreaker, tel *Telemetry) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if cb.CheckRequest() == "OPEN" {
			w.WriteHeader(http.StatusTooManyRequests)
			return
		}

		start := time.Now()
		shardID := chi.URLParam(r, "shard_id")
		data, err := store.Read(shardID)
		if os.IsNotExist(err) {
			cb.RecordResult(true)
			w.WriteHeader(http.StatusNotFound)
			return
		}
		if err != nil {
			cb.RecordResult(false)
			w.WriteHeader(http.StatusInternalServerError)
			return
		}

		digest := sha256.Sum256(data)
		computedHash := hex.EncodeToString(digest[:])
		w.Header().Set("ETag", `"`+computedHash+`"`)

		ifNoneMatch := strings.Trim(r.Header.Get("If-None-Match"), `"`)
		if ifNoneMatch != "" && ifNoneMatch == computedHash {
			cb.RecordResult(true)
			tel.Post("shard_get_304", map[string]any{"shard_id": shardID})
			w.WriteHeader(http.StatusNotModified)
			return
		}

		cb.RecordResult(true)
		w.Header().Set("Content-Type", "application/octet-stream")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write(data)
		tel.Post("shard_get", map[string]any{
			"shard_id":    shardID,
			"bytes":       len(data),
			"duration_ms": time.Since(start).Milliseconds(),
			"etag_hit":    false,
		})
	}
}

func DeleteShardHandler(store *ShardStore, tel *Telemetry) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		shardID := chi.URLParam(r, "shard_id")
		_ = store.Delete(shardID)
		tel.Post("shard_delete", map[string]any{"shard_id": shardID})
		w.WriteHeader(http.StatusNoContent)
	}
}
