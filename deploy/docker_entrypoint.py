#!/usr/bin/env python3
"""Container entrypoint: run the web app as an unprivileged user (MBT-021).

The data volume (MBT_DATA_ROOT, /data on Fly) is mounted at run time and is
owned by root, including files written by older images that ran as root. So
the container starts as root only long enough to give that directory to the
app user, then drops to it for good and execs the real command. If the drop
does not work the container stops instead of carrying on as root.

When the container is already started as a non-root user (docker run --user,
or a platform that forces it) nothing is changed and the command just runs.
"""
from __future__ import annotations

import os
import pwd
import sys

RUN_AS = 'mbt'


def fix_ownership(path: str, uid: int, gid: int) -> int:
    """Give path and everything under it to uid:gid. Symlinks are not followed."""
    changed = 0
    if not os.path.isdir(path):
        os.makedirs(path, exist_ok=True)
    for root, dirs, files in os.walk(path, followlinks=False):
        for name in [root] + [os.path.join(root, n) for n in dirs + files]:
            try:
                st = os.lstat(name)
            except FileNotFoundError:
                continue
            if st.st_uid != uid or st.st_gid != gid:
                os.lchown(name, uid, gid)
                changed += 1
    return changed


def drop_privileges(user: str = RUN_AS) -> None:
    pw = pwd.getpwnam(user)
    os.setgroups([])
    os.setgid(pw.pw_gid)
    os.setuid(pw.pw_uid)
    if os.geteuid() == 0 or os.getuid() == 0:
        raise SystemExit('entrypoint: could not drop root; refusing to start')
    os.environ['HOME'] = pw.pw_dir
    os.environ['USER'] = user


def main(argv: list[str]) -> None:
    if not argv:
        raise SystemExit('entrypoint: no command given')
    if os.geteuid() == 0:
        pw = pwd.getpwnam(RUN_AS)
        for path in (os.environ.get('MBT_DATA_ROOT') or '/data', '/app/config'):
            if path:
                fix_ownership(path, pw.pw_uid, pw.pw_gid)
        drop_privileges(RUN_AS)
    os.execvp(argv[0], argv)


if __name__ == '__main__':
    main(sys.argv[1:])
