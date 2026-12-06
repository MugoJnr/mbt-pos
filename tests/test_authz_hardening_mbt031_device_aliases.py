"""MBT-031 regression: client-supplied device aliases cannot claim another
PC's licence seat.

Original attack: activate() and validate() matched an existing seat on any
id in the client's alias list. Someone holding the key could send their own
id plus the shop's MBT-PC-XXXXXXXX (32-bit, shown in the app) and get
"Already activated" with that PC's token, so the seat limit did not hold.
A devices row registered in another organisation could also be used to
expand an alias into someone else's seat.
"""
from __future__ import annotations

from urllib.parse import unquote

from backend.cloud.license_server import CloudLicenseServer


def _param(query, name):
    key = f'{name}=eq.'
    for part in query.split('&'):
        if part.startswith(key):
            return unquote(part[len(key):])
    return None


class _Server(CloudLicenseServer):
    """In-memory PostgREST stand-in that honours the filters used here."""

    def __init__(self, org='org-shop'):
        super().__init__()
        self.lic = {
            'id': 'L1', 'license_key': 'MBT-PRO-KEY', 'plan': 'pro', 'status': 'active',
            'max_devices': 1, 'activated_devices': 0, 'expires_at': None,
            'assigned_email': '', 'reserved_device_id': '', 'product_id': 'mbt-pos',
            'org_id': org,
        }
        self.activations, self.devices = [], []

    def _match(self, row, query, cols):
        for col in cols:
            want = _param(query, col)
            if want is not None and str(row.get(col) or '') != want:
                return False
        return True

    def _rows(self, table, query):
        if table == 'licenses':
            return [dict(self.lic)] if 'MBT-PRO-KEY' in query or 'id=eq.L1' in query else []
        if table == 'devices':
            return [dict(r) for r in self.devices
                    if self._match(r, query, ('device_id', 'hardware_fingerprint', 'org_id'))]
        if table == 'license_activations':
            out = []
            for r in self.activations:
                if not self._match(r, query, ('license_id', 'device_id')):
                    continue
                if 'is_active=eq.true' in query and not r.get('is_active'):
                    continue
                if 'is_active=eq.false' in query and r.get('is_active'):
                    continue
                out.append(dict(r))
            return out
        return []

    def _insert(self, table, row, **_kw):
        if table == 'license_activations':
            for i, r in enumerate(self.activations):
                if r['license_id'] == row['license_id'] and r['device_id'] == row['device_id']:
                    self.activations[i] = {**r, **row}
                    return
            self.activations.append({'id': f"A{len(self.activations) + 1}", **row})

    def _update(self, table, query, patch):
        if table == 'licenses':
            self.lic.update(patch)
        elif table == 'license_activations':
            aid = _param(query, 'id')
            for r in self.activations:
                if r.get('id') == aid:
                    r.update(patch)

    def _log_history(self, *a, **k):
        pass


VICTIM = 'MBT-PC-5A7C91D2'
VICTIM_FP = 'a' * 40


def _shop_activated():
    s = _Server()
    s.devices.append({'device_id': VICTIM, 'hardware_fingerprint': VICTIM_FP, 'org_id': 'org-shop'})
    ok, msg, data = s.activate('MBT-PRO-KEY', VICTIM, 'org-shop', device_aliases=[VICTIM_FP])
    assert ok, msg
    return s, data['token']


def test_alias_of_another_pc_does_not_reuse_its_seat():
    s, victim_token = _shop_activated()
    ok, msg, data = s.activate('MBT-PRO-KEY', 'MBT-PC-ATTACK01', 'org-other',
                               device_aliases=[VICTIM])
    assert not ok and 'limit' in msg.lower()
    assert not data
    assert [a['device_id'] for a in s.activations] == [VICTIM]
    assert s.activations[0]['activation_token'] == victim_token


def test_alias_of_another_pc_does_not_validate():
    s, _ = _shop_activated()
    ok, msg, _ = s.validate('MBT-PRO-KEY', 'MBT-PC-ATTACK01', device_aliases=[VICTIM])
    assert not ok and 'not activated' in msg.lower()


def test_devices_row_in_another_org_cannot_link_to_the_seat():
    s, _ = _shop_activated()
    # Attacker registers their own org's device row pairing a fingerprint
    # they control with the shop's MBT-PC id.
    attacker_fp = 'b' * 40
    s.devices.append({'device_id': VICTIM, 'hardware_fingerprint': attacker_fp,
                      'org_id': 'org-other'})
    ok, msg, _ = s.validate('MBT-PRO-KEY', 'MBT-PC-ATTACK01', device_aliases=[attacker_fp])
    assert not ok
    ok, msg, _ = s.activate('MBT-PRO-KEY', 'MBT-PC-ATTACK01', 'org-other',
                            device_aliases=[attacker_fp])
    assert not ok and 'limit' in msg.lower()


def test_new_seat_never_overwrites_another_pc_row():
    s, victim_token = _shop_activated()
    s.lic['max_devices'] = 2
    ok, msg, _ = s.activate('MBT-PRO-KEY', 'c' * 40, 'org-other', device_aliases=[VICTIM])
    assert ok, msg
    victim_rows = [a for a in s.activations if a['device_id'] == VICTIM]
    assert len(victim_rows) == 1 and victim_rows[0]['activation_token'] == victim_token
    assert len(s.activations) == 2


def test_alias_format_and_count_are_limited():
    s = _Server()
    ids = s._activation_device_ids('MBT-PC-AAAA1111', ['x' * 500, "a' or 1=1", *[f'{i:040x}' for i in range(10)]])
    assert ids[0] == 'MBT-PC-AAAA1111'
    assert len(ids) == 5
    assert all(len(i) == 40 for i in ids[1:])


def test_same_pc_still_matches_its_seat():
    s, token = _shop_activated()
    # Same PC, normal heartbeat.
    assert s.validate('MBT-PRO-KEY', VICTIM, device_aliases=[VICTIM_FP])[0]
    # Same PC after its MBT-PC id was regenerated: the fingerprint, linked in
    # the shop's own org, still finds the seat without using another one.
    ok, msg, data = s.activate('MBT-PRO-KEY', 'MBT-PC-NEWID001', 'org-shop',
                               device_aliases=[VICTIM_FP])
    assert ok and 'already' in msg.lower() and data['token'] == token
    assert len(s.activations) == 1
    # A linked MBT-PC alias in the shop's org is accepted.
    s.devices.append({'device_id': VICTIM, 'hardware_fingerprint': 'MBT-PC-OLDID002',
                      'org_id': 'org-shop'})
    assert s.validate('MBT-PRO-KEY', 'MBT-PC-OLDID002', device_aliases=[VICTIM])[0]


def test_fallback_device_id_is_long_and_random(monkeypatch):
    from backend.cloud_backup import device_manager
    import licensing.license_engine as le
    monkeypatch.setattr(le, '_win_machine_guid', lambda: '')
    ids = {device_manager.generate_device_id() for _ in range(20)}
    assert len(ids) == 20
    assert all(len(i) == len('MBT-PC-') + 8 for i in ids)
