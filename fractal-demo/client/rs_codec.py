import math

import zfec


FORMAT_PARAMS = {
    "RS_4_2": (4, 2),
    "RS_10_4": (10, 4),
}


def split_for_encode(raw_bytes: bytes, k: int) -> list[bytes]:
    block_size = math.ceil(len(raw_bytes) / k) if k > 0 else len(raw_bytes)
    blocks: list[bytes] = []
    for i in range(k):
        chunk = raw_bytes[i * block_size : (i + 1) * block_size]
        blocks.append(chunk.ljust(block_size, b"\x00"))
    return blocks


def encode(raw_bytes: bytes, fmt: str) -> list[bytes]:
    k, m = FORMAT_PARAMS[fmt]
    enc = zfec.Encoder(k, k + m)
    blocks = split_for_encode(raw_bytes, k)
    return enc.encode(blocks)


def decode(shard_map: dict[int, bytes], fmt: str, raw_size: int) -> bytes:
    k, m = FORMAT_PARAMS[fmt]
    dec = zfec.Decoder(k, k + m)
    indices = sorted(shard_map.keys())[:k]
    shards = [shard_map[i] for i in indices]
    decoded_blocks = dec.decode(shards, indices)
    raw = b"".join(decoded_blocks)
    return raw[:raw_size]


def spot_validate(
    data_shards: list[bytes],
    received_parity: list[bytes],
    k: int,
    m: int,
) -> tuple[bool, int | None]:
    enc = zfec.Encoder(k, k + m)
    all_expected = enc.encode(data_shards)
    expected_parity = all_expected[k:]

    for i, (expected, got) in enumerate(zip(expected_parity, received_parity)):
        if expected != got:
            return False, i
    return True, None
