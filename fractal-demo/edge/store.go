package main

import (
	"errors"
	"os"
	"path/filepath"
)

type ShardStore struct {
	baseDir string
}

func NewShardStore(baseDir string) (*ShardStore, error) {
	if err := os.MkdirAll(baseDir, 0o755); err != nil {
		return nil, err
	}
	return &ShardStore{baseDir: baseDir}, nil
}

func (s *ShardStore) Write(shardID string, data []byte) error {
	return os.WriteFile(filepath.Join(s.baseDir, shardID), data, 0o644)
}

func (s *ShardStore) Read(shardID string) ([]byte, error) {
	return os.ReadFile(filepath.Join(s.baseDir, shardID))
}

func (s *ShardStore) Delete(shardID string) error {
	err := os.Remove(filepath.Join(s.baseDir, shardID))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}

func (s *ShardStore) Count() int {
	entries, err := os.ReadDir(s.baseDir)
	if err != nil {
		return 0
	}
	return len(entries)
}
