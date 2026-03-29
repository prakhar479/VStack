import hashlib


def compute_merkle_root(shard_hashes_hex: list[str]) -> str:
    if not shard_hashes_hex:
        return "0" * 64

    # Plan rule for REP_3: SHA256(h0 || h1 || h2).
    if len(shard_hashes_hex) == 3:
        joined = b"".join(bytes.fromhex(h) for h in shard_hashes_hex)
        return hashlib.sha256(joined).hexdigest()

    layer = [bytes.fromhex(h) for h in shard_hashes_hex]
    while len(layer) > 1:
        if len(layer) % 2 == 1:
            layer.append(layer[-1])
        next_layer: list[bytes] = []
        for i in range(0, len(layer), 2):
            next_layer.append(hashlib.sha256(layer[i] + layer[i + 1]).digest())
        layer = next_layer
    return layer[0].hex()
