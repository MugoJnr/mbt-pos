"""Create the Portal licence-lease signing key (MBT-033).

    python scripts/license_signing_key.py keygen --out /secure/place/mbt_lease_signing.pem [--kid mbt-lease-1]
    python scripts/license_signing_key.py pubkey /secure/place/mbt_lease_signing.pem [--kid mbt-lease-1]

keygen writes an Ed25519 private key (PKCS#8 PEM, file mode 0600) and prints:
  * the line to paste into licensing/lease.py PINNED_LEASE_PUBLIC_KEYS (public, safe to commit)
  * the Portal environment variables (MBT_LICENSE_SIGNING_KEY / _KID)

Never commit the private key, never put it on a shop PC. It refuses to write
inside this repository.
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _print_public(priv, kid: str) -> None:
    from licensing.lease import public_key_b64
    pub = public_key_b64(priv)
    print('# licensing/lease.py')
    print(f"PINNED_LEASE_PUBLIC_KEYS = {{'{kid}': '{pub}'}}")
    print('# Portal host environment (keep secret):')
    print('MBT_LICENSE_SIGNING_KEY=<contents of the PEM file>')
    print(f'MBT_LICENSE_SIGNING_KID={kid}')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    k = sub.add_parser('keygen')
    k.add_argument('--out', required=True)
    k.add_argument('--kid', default='mbt-lease-1')
    p = sub.add_parser('pubkey')
    p.add_argument('path')
    p.add_argument('--kid', default='mbt-lease-1')
    a = ap.parse_args(argv)

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization

    if a.cmd == 'keygen':
        out = os.path.abspath(a.out)
        if os.path.commonpath([out, ROOT]) == ROOT:
            print('Refusing to write the private key inside the repository.', file=sys.stderr)
            return 2
        if os.path.exists(out):
            print(f'{out} exists; not overwriting.', file=sys.stderr)
            return 2
        priv = Ed25519PrivateKey.generate()
        pem = priv.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(pem)
        print(f'Private key written to {out} (mode 0600).')
        _print_public(priv, a.kid)
        return 0
    from licensing.lease import load_private_key
    with open(a.path, 'r', encoding='ascii') as f:
        priv = load_private_key(f.read())
    _print_public(priv, a.kid)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
