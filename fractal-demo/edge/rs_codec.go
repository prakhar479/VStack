package main

import (
	"errors"

	"github.com/klauspost/reedsolomon"
)

type RSCodec struct{}

func NewRSCodec() *RSCodec {
	return &RSCodec{}
}

func FormatParams(format string) (int, int, error) {
	switch format {
	case "REP_3":
		return 1, 2, nil
	case "RS_4_2":
		return 4, 2, nil
	case "RS_10_4":
		return 10, 4, nil
	default:
		return 0, 0, errors.New("unsupported format")
	}
}

func (r *RSCodec) Encode(raw []byte, format string) (map[int][]byte, error) {
	k, m, err := FormatParams(format)
	if err != nil {
		return nil, err
	}

	if format == "REP_3" {
		out := map[int][]byte{}
		for i := 0; i < 3; i++ {
			cpy := make([]byte, len(raw))
			copy(cpy, raw)
			out[i] = cpy
		}
		return out, nil
	}

	enc, err := reedsolomon.New(k, m)
	if err != nil {
		return nil, err
	}
	shards, err := enc.Split(raw)
	if err != nil {
		return nil, err
	}
	if err := enc.Encode(shards); err != nil {
		return nil, err
	}
	out := map[int][]byte{}
	for i, sh := range shards {
		cpy := make([]byte, len(sh))
		copy(cpy, sh)
		out[i] = cpy
	}
	return out, nil
}

func (r *RSCodec) Decode(shardMap map[int][]byte, format string, rawSize int) ([]byte, error) {
	k, m, err := FormatParams(format)
	if err != nil {
		return nil, err
	}

	if format == "REP_3" {
		for _, shard := range shardMap {
			if len(shard) > rawSize {
				return shard[:rawSize], nil
			}
			return shard, nil
		}
		return nil, errors.New("no replica shard available")
	}

	enc, err := reedsolomon.New(k, m)
	if err != nil {
		return nil, err
	}
	total := k + m
	shards := make([][]byte, total)
	for idx, data := range shardMap {
		if idx < 0 || idx >= total {
			continue
		}
		cpy := make([]byte, len(data))
		copy(cpy, data)
		shards[idx] = cpy
	}
	if err := enc.Reconstruct(shards); err != nil {
		return nil, err
	}

	buf := make([]byte, 0, rawSize)
	for i := 0; i < k; i++ {
		buf = append(buf, shards[i]...)
		if len(buf) >= rawSize {
			return buf[:rawSize], nil
		}
	}
	if len(buf) > rawSize {
		return buf[:rawSize], nil
	}
	return buf, nil
}
