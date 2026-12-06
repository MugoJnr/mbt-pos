"""Offline release signing for MBT POS installers (MBT-009).

Run on the release machine only. The private key must never be committed
or copied onto a shop PC.

  keygen  --out DIR         new RSA-3072 key: DIR/update_signing_private.pem
                            (encrypted with MBT_UPDATE_KEY_PASSPHRASE or a
                            prompt), DIR/update_pubkey.pem and
                            DIR/update_pubkey.xml (copy both public files to
                            deploy/ before building the installer)
  sign INSTALLER --version V --key PRIVATE_PEM
                            writes INSTALLER.sig (upload it next to the
                            installer and its .sha256 on the release)
"""
from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import padding, rsa  # noqa: E402

from backend.update_signing import signed_message  # noqa: E402


def _passphrase(confirm: bool) -> bytes:
    env = os.environ.get('MBT_UPDATE_KEY_PASSPHRASE')
    if env:
        return env.encode()
    p1 = getpass.getpass('Release key passphrase: ')
    if confirm and getpass.getpass('Again: ') != p1:
        raise SystemExit('passphrases differ')
    if len(p1) < 12:
        raise SystemExit('use at least 12 characters')
    return p1.encode()


def _b64_int(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, 'big')
    return base64.b64encode(raw).decode()


def public_key_xml(pub) -> str:
    """.NET RSAKeyValue XML for the PowerShell helper."""
    nums = pub.public_numbers()
    return (f'<RSAKeyValue><Modulus>{_b64_int(nums.n)}</Modulus>'
            f'<Exponent>{_b64_int(nums.e)}</Exponent></RSAKeyValue>')


def keygen(out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    priv_path = os.path.join(out_dir, 'update_signing_private.pem')
    if os.path.exists(priv_path):
        raise SystemExit(f'{priv_path} exists; refusing to overwrite')
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    enc = serialization.BestAvailableEncryption(_passphrase(True))
    with open(priv_path, 'wb') as f:
        f.write(key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8, enc))
    pub = key.public_key()
    with open(os.path.join(out_dir, 'update_pubkey.pem'), 'wb') as f:
        f.write(pub.public_bytes(serialization.Encoding.PEM,
                                 serialization.PublicFormat.SubjectPublicKeyInfo))
    with open(os.path.join(out_dir, 'update_pubkey.xml'), 'w', encoding='ascii') as f:
        f.write(public_key_xml(pub))
    print(f'wrote {priv_path} (keep offline) and the two public files')


def sign(installer: str, version: str, key_path: str) -> str:
    h = hashlib.sha256()
    with open(installer, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    msg = signed_message(version, h.hexdigest())
    with open(key_path, 'rb') as f:
        key = serialization.load_pem_private_key(f.read(), password=_passphrase(False))
    sig = key.sign(msg, padding.PKCS1v15(), hashes.SHA256())
    out = installer + '.sig'
    with open(out, 'w', encoding='ascii') as f:
        f.write(base64.b64encode(sig).decode() + '\n')
    print(f'wrote {out}')
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    k = sub.add_parser('keygen')
    k.add_argument('--out', required=True)
    s = sub.add_parser('sign')
    s.add_argument('installer')
    s.add_argument('--version', required=True)
    s.add_argument('--key', required=True)
    a = ap.parse_args(argv)
    if a.cmd == 'keygen':
        keygen(a.out)
    else:
        sign(a.installer, a.version, a.key)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
