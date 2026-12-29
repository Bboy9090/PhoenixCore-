#!/usr/bin/env python3
"""Sign an ARCWYRE Drive recipe (Ed25519, RFC 8032) for authors.

    python3 sign_recipe.py keygen --out author.key          # 32-byte seed, keep private
    python3 sign_recipe.py pubkey --key author.key           # give this to people who trust you
    python3 sign_recipe.py sign --key author.key recipe.json --out recipe.signed.json

The signature covers b"arcwyre-drive.recipe.v1\\n" + canonical JSON of the recipe
without its "signature" field (keys sorted at every level, no whitespace). The
desktop app verifies it only against keys the person explicitly trusted.
Pure Python, no third-party packages; slow but fine for small documents.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

CONTEXT = b"arcwyre-drive.recipe.v1\n"
P = 2**255 - 19
L = 2**252 + 27742317777372353535851937790883648493
D = (-121665 * pow(121666, P - 2, P)) % P
I = pow(2, (P - 1) // 4, P)


def _recover_x(y: int, sign: int) -> int:
    x2 = (y * y - 1) * pow(D * y * y + 1, P - 2, P) % P
    x = pow(x2, (P + 3) // 8, P)
    if (x * x - x2) % P:
        x = x * I % P
    if x & 1 != sign:
        x = P - x
    return x


_BY = 4 * pow(5, P - 2, P) % P
_B = (_recover_x(_BY, 0), _BY, 1, _recover_x(_BY, 0) * _BY % P)


def _add(a, b):
    x1, y1, z1, t1 = a
    x2, y2, z2, t2 = b
    A = (y1 - x1) * (y2 - x2) % P
    B = (y1 + x1) * (y2 + x2) % P
    C = 2 * t1 * t2 * D % P
    Dd = 2 * z1 * z2 % P
    E, F, G, H = B - A, Dd - C, Dd + C, B + A
    return (E * F % P, G * H % P, F * G % P, E * H % P)


def _mul(s: int, point):
    q = (0, 1, 1, 0)
    while s:
        if s & 1:
            q = _add(q, point)
        point = _add(point, point)
        s >>= 1
    return q


def _encode(point) -> bytes:
    x, y, z, _ = point
    zi = pow(z, P - 2, P)
    x, y = x * zi % P, y * zi % P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _expand(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(seed: bytes) -> bytes:
    a, _ = _expand(seed)
    return _encode(_mul(a, _B))


def sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _expand(seed)
    pk = _encode(_mul(a, _B))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % L
    R = _encode(_mul(r, _B))
    k = int.from_bytes(hashlib.sha512(R + pk + message).digest(), "little") % L
    return R + ((r + k * a) % L).to_bytes(32, "little")


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def key_id(pk: bytes) -> str:
    return hashlib.sha256(pk).hexdigest()[:16]


def sign_recipe(recipe: dict, seed: bytes) -> dict:
    body = {k: v for k, v in recipe.items() if k != "signature"}
    signature = sign(seed, CONTEXT + canonical(body).encode("utf-8"))
    return {
        **body,
        "signature": {"key_id": key_id(public_key(seed)), "ed25519": signature.hex()},
    }


def _read_seed(path: Path) -> bytes:
    seed = bytes.fromhex(path.read_text().strip())
    if len(seed) != 32:
        raise SystemExit("key file must hold 64 hex characters")
    return seed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    k = sub.add_parser("keygen")
    k.add_argument("--out", type=Path, required=True)
    pk = sub.add_parser("pubkey")
    pk.add_argument("--key", type=Path, required=True)
    s = sub.add_parser("sign")
    s.add_argument("--key", type=Path, required=True)
    s.add_argument("recipe", type=Path)
    s.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "keygen":
        if args.out.exists():
            raise SystemExit(f"{args.out} exists; refusing to overwrite a key")
        fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(os.urandom(32).hex() + "\n")
        print(
            json.dumps(
                {
                    "key_file": str(args.out),
                    "public_key": public_key(_read_seed(args.out)).hex(),
                }
            )
        )
    elif args.command == "pubkey":
        pub = public_key(_read_seed(args.key))
        print(json.dumps({"public_key": pub.hex(), "key_id": key_id(pub)}))
    else:
        signed = sign_recipe(
            json.loads(args.recipe.read_text(encoding="utf-8")), _read_seed(args.key)
        )
        args.out.write_text(
            json.dumps(signed, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(
            json.dumps(
                {"signed": str(args.out), "key_id": signed["signature"]["key_id"]}
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
