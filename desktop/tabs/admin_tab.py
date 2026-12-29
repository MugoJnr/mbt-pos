"""MBT POS - Admin | MugoByte Technologies"""
import json
from PyQt5.QtWidgets import *
from PyQt5.QtCore    import *
from PyQt5.QtGui     import *
from desktop.utils.theme   import C
from desktop.utils.widgets import (Card, H2, Caption, PrimaryBtn, SecondaryBtn,
                                    DangerBtn, GhostBtn, SearchBar, make_table, tbl_item,
                                    tbl_center, page_layout, page_intro, wrap_table_card,
                                    Badge)
from desktop.utils.security import (
    ALL_DESKTOP_TABS, default_tab_permissions, can_assign_role,
    is_superadmin_role, is_shop_admin_role, role_display_name,
    require_permission,
)
from desktop.utils.option_lists import USER_ROLES, USER_ROLE_LABELS
from desktop.utils.select_controls import Select

ALL_TABS = ALL_DESKTOP_TABS
TAB_LABELS = {
    'dashboard': 'Dashboard',
    'sales': 'Point of Sale',
    'receipts': 'Receipts',
    'inventory': 'Inventory',
    'consumption': 'Internal Consumption',
    'debt': 'Debt',
    'accounting': 'Finance',
    'reports': 'Reports',
    'notes': 'Notes',
    'settings': 'Settings',
    'admin': 'Users',
    'license': 'License',
    'diagnostics': 'Diagnostics',
    'security': 'Security',
    'ai_ops': 'AI Operations',
}


def _fmt_last_login(raw):
    if not raw:
        return 'Never'
    s = str(raw).strip()
    if not s or s.lower() == 'never':
        return 'Never'
    # ISO / sqlite → readable date
    s = s.replace('T', ' ')[:16]
    return s


class AdminTab(QWidget):
    def __init__(self, api, user, db_path, config_getter):
        super().__init__()
        self.api=api; self.user=user; self.db_path=db_path; self.config_getter=config_getter
        self.users=[]; self._uid=None; self._build()

    def _build(self):
        if self.user.get('user',{}).get('role','') not in ('admin', 'superadmin'):
            lay=QVBoxLayout(self); lay.setAlignment(Qt.AlignCenter)
            lbl=QLabel('Administrator access required.'); lbl.setStyleSheet(f"color:{C['text2']}; font-size:16px;")
            lay.addWidget(lbl); return
        lay, _ = page_layout(self)

        add=PrimaryBtn('+ New User', 40); add.setFixedWidth(130); add.clicked.connect(self._add)
        intro, _ = page_intro(
            'Users & Access',
            'Manage staff accounts, roles, and per-tab access.',
            add)
        lay.addLayout(intro)

        tb=QHBoxLayout(); tb.setSpacing(8)
        self._search=SearchBar('Search users…')
        self._search.textChanged.connect(self._filter); tb.addWidget(self._search, 1)
        ref=GhostBtn('Refresh', 40); ref.clicked.connect(self.refresh)
        tb.addWidget(ref); lay.addLayout(tb)

        split=QSplitter(Qt.Horizontal)
        lw=QWidget(); ll=QVBoxLayout(lw); ll.setContentsMargins(0,0,0,0); ll.setSpacing(10)
        self._tbl=make_table(['Username','Full Name','Role','Status','Last Login'], stretch_col=1, row_height=44)
        self._tbl.horizontalHeader().setSectionResizeMode(0,QHeaderView.Fixed); self._tbl.setColumnWidth(0,110)
        self._tbl.horizontalHeader().setSectionResizeMode(2,QHeaderView.Fixed); self._tbl.setColumnWidth(2,168)
        self._tbl.horizontalHeader().setSectionResizeMode(3,QHeaderView.Fixed); self._tbl.setColumnWidth(3,90)
        self._tbl.horizontalHeader().setSectionResizeMode(4,QHeaderView.Fixed); self._tbl.setColumnWidth(4,130)
        self._tbl.clicked.connect(self._on_sel)
        self._users_card = wrap_table_card(self._tbl, 'All Users')
        ll.addWidget(self._users_card, 1)
        self._users_sparse = Caption('')
        self._users_sparse.setAlignment(Qt.AlignCenter)
        self._users_sparse.setWordWrap(True)
        self._users_sparse.setStyleSheet(
            f"color:{C['text2']}; font-size:13px; font-weight:600; "
            f"background:transparent; padding:12px 16px;")
        self._users_sparse.hide()
        ll.addWidget(self._users_sparse, 0)
        split.addWidget(lw)

        rw=QWidget(); rw.setMinimumWidth(280); rw.setMaximumWidth(340)
        rl=QVBoxLayout(rw); rl.setContentsMargins(12,0,0,0); rl.setSpacing(12)
        rl.addWidget(H2('Permissions'))
        self._cap_btn=SecondaryBtn('Capabilities', 40); self._cap_btn.setEnabled(False); self._cap_btn.clicked.connect(self._capabilities)
        rl.addWidget(self._cap_btn)
        self._disc_btn=SecondaryBtn('Discount limit', 40); self._disc_btn.setEnabled(False)
        self._disc_btn.setToolTip('Largest discount this person may give, as a percent of the sale. Blank means no limit.')
        self._disc_btn.clicked.connect(self._discount_limit)
        rl.addWidget(self._disc_btn)
        pc=Card(); pl=pc.layout_v()
        self._perms_card = pc
        self._sel_lbl=Caption('Select a user')
        roles = list(USER_ROLES)
        if not is_superadmin_role(self.user.get('user',{}).get('role','')):
            roles = [r for r in roles if r != 'superadmin']
        self._role_cb = Select(
            placeholder='Select a user first',
            items=[(USER_ROLE_LABELS.get(r, r), r) for r in roles],
        )
        self._role_cb.setMinimumHeight(40)
        self._role_cb.setEnabled(False)
        self._role_cb.currentIndexChanged.connect(lambda *_: self._on_role_preset())
        pl.addWidget(self._sel_lbl); pl.addWidget(QLabel('Role:')); pl.addWidget(self._role_cb)
        self._chks={}
        chk_host = QWidget()
        chk_host.setObjectName('adminChkHost')
        self._chk_host = chk_host
        chk_lay = QVBoxLayout(chk_host)
        chk_lay.setContentsMargins(0, 0, 0, 0)
        chk_lay.setSpacing(2)
        ops = [
            'dashboard', 'sales', 'receipts', 'inventory', 'consumption', 'debt',
            'accounting', 'reports', 'notes', 'ai_ops', 'admin', 'settings',
        ]
        system = ['license', 'diagnostics', 'security']
        def _sec(title):
            lbl = QLabel(title)
            lbl.setStyleSheet(
                f"color:{C['muted']}; font-size:10px; font-weight:800; letter-spacing:1px; "
                f"background:transparent; padding:8px 0 4px 0;")
            chk_lay.addWidget(lbl)
        _sec('TAB ACCESS')
        for tid in ops:
            if tid not in ALL_TABS:
                continue
            cb=QCheckBox(TAB_LABELS.get(tid,tid)); cb.setEnabled(False)
            self._chks[tid]=cb; chk_lay.addWidget(cb)
        _sec('SYSTEM')
        for tid in system:
            if tid not in ALL_TABS:
                continue
            cb=QCheckBox(TAB_LABELS.get(tid,tid)); cb.setEnabled(False)
            self._chks[tid]=cb; chk_lay.addWidget(cb)
        # Any leftover tabs not in the groups above
        for tid in ALL_TABS:
            if tid in self._chks:
                continue
            cb=QCheckBox(TAB_LABELS.get(tid,tid)); cb.setEnabled(False)
            self._chks[tid]=cb; chk_lay.addWidget(cb)
        chk_scroll = QScrollArea()
        chk_scroll.setWidgetResizable(True)
        chk_scroll.setFrameShape(QFrame.NoFrame)
        chk_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        chk_scroll.setMinimumHeight(180)
        chk_scroll.setStyleSheet('QScrollArea{border:none;background:transparent;}')
        chk_scroll.setWidget(chk_host)
        pl.addWidget(chk_scroll, 1)
        self._set_perms_dimmed(True)
        rl.addWidget(pc, 1)
        self._save_btn=PrimaryBtn('Save Permissions', 40); self._save_btn.setEnabled(False); self._save_btn.clicked.connect(self._save_perms)
        self._id_btn=SecondaryBtn('Edit identity', 40); self._id_btn.setEnabled(False); self._id_btn.clicked.connect(self._edit_identity)
        self._pw_btn=SecondaryBtn('Reset Password', 40); self._pw_btn.setEnabled(False); self._pw_btn.clicked.connect(self._reset_pw)
        self._tog_btn=DangerBtn('Deactivate', 40); self._tog_btn.setEnabled(False); self._tog_btn.clicked.connect(self._toggle)
        self._perms_hint=Caption('Select a user in the table to edit role and tab access.')
        self._perms_hint.setWordWrap(True)
        self._perms_hint.setStyleSheet(
            f"color:{C['text2']}; font-size:12px; background:transparent; padding:4px 2px;")
        rl.addWidget(self._save_btn); rl.addWidget(self._id_btn); rl.addWidget(self._pw_btn); rl.addWidget(self._tog_btn)
        rl.addWidget(self._perms_hint)
        rl.addSpacing(8)
        split.addWidget(rw); lay.addWidget(split, 1)
        lay.addWidget(H2('Audit Log'))
        self._audit=make_table(['Time','User','Action','Module','Detail'], stretch_col=4, row_height=32)
        self._audit.setMaximumHeight(160)
        self._audit.cellDoubleClicked.connect(self._open_audit)
        lay.addWidget(wrap_table_card(self._audit))
        # Clearance so Copilot FAB never covers Deactivate / audit footer
        lay.addSpacing(72)

    def on_show(self):
        self.refresh()
        if not hasattr(self, '_poll'):
            self._poll = QTimer(self)
            self._poll.timeout.connect(self._quiet_refresh)
        self._poll.start(4000)

    def hideEvent(self, event):
        if hasattr(self, '_poll'):
            self._poll.stop()
        super().hideEvent(event)

    def _quiet_refresh(self):
        """Pick up account changes made on the other screen without a manual Refresh."""
        if not self.isVisible() or not hasattr(self, '_tbl'):
            return
        if self._uid and hasattr(self, '_role_cb'):
            current = next((u for u in self.users if u.get('id') == self._uid), None)
            chosen = self._role_cb.current_value()
            if current and chosen and str(chosen) != str(current.get('role') or ''):
                return
        fresh = self.api.get_users() or []
        def signature(rows):
            return [
                (u.get('id'), u.get('username'), u.get('role'), u.get('is_active'), u.get('full_name'))
                for u in rows
            ]
        if signature(fresh) == signature(self.users):
            return
        self.users = fresh
        self._populate(self.users)
        self._load_audit()

    def refresh(self):
        if self.user.get('user',{}).get('role','') not in ('admin', 'superadmin'): return
        self.users=self.api.get_users() or []; self._populate(self.users); self._load_audit()
    def _filter(self):
        q=self._search.text().lower()
        self._populate([u for u in self.users if q in u.get('username','').lower() or q in (u.get('public_name') or u.get('full_name') or '').lower()])
    def _populate(self, users):
        self._tbl.setRowCount(0)
        for i,u in enumerate(users):
            self._tbl.insertRow(i); active=u.get('is_active',1)
            self._tbl.setItem(i,0,tbl_item(u.get('username','')))
            self._tbl.setItem(i,1,tbl_item(u.get('public_name') or u.get('full_name') or ''))
            role_lbl = role_display_name(u.get('role',''))
            # Table uses short label; full title in tooltip
            short = role_lbl.split('(')[0].strip() if '(' in role_lbl else role_lbl
            role_it = tbl_center(short, C['gold'])
            role_it.setToolTip(role_lbl)
            self._tbl.setItem(i,2,role_it)
            self._tbl.setItem(i,3,tbl_center('Active' if active else 'Inactive', C['ok'] if active else C['err']))
            self._tbl.setItem(i,4,tbl_item(_fmt_last_login(u.get('last_login'))))
        # A short fixed height left one or two accounts inside a stretched empty
        # card, so the list looked blank until a later refresh unlocked it.
        self._tbl.setMinimumHeight(160)
        self._tbl.setMaximumHeight(16777215)
        self._tbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._tbl.resizeRowsToContents()
        self._tbl.viewport().update()
        sparse = len(users) < 3
        if hasattr(self, '_users_sparse'):
            if sparse and users:
                self._users_sparse.setText(
                    f'{len(users)} staff account{"s" if len(users) != 1 else ""} · '
                    'Select a row to edit roles and tab access, or add another user.')
                self._users_sparse.show()
            elif not users:
                self._users_sparse.setText(
                    'No users yet — click + New User to invite your first staff account.')
                self._users_sparse.show()
            else:
                self._users_sparse.hide()
        # Keep the open account selected so Deactivate/Activate matches the new status.
        kept = False
        if self._uid and self._tbl.rowCount() > 0:
            for row in range(self._tbl.rowCount()):
                item = self._tbl.item(row, 0)
                name = item.text() if item else ''
                if any(u.get('id') == self._uid and u.get('username') == name for u in users):
                    self._tbl.selectRow(row)
                    try:
                        self._on_sel(self._tbl.currentIndex())
                    except Exception:
                        pass
                    kept = True
                    break
        if users and not kept and not self._uid and self._tbl.rowCount() > 0:
            self._tbl.selectRow(0)
            try:
                self._on_sel(self._tbl.currentIndex())
            except Exception:
                pass
        # Keep Save Permissions disabled until a row is chosen
        elif not self._uid and hasattr(self, '_save_btn'):
            self._save_btn.setEnabled(False)
            if hasattr(self, '_cap_btn'):
                self._cap_btn.setEnabled(False)
            if hasattr(self, '_disc_btn'):
                self._disc_btn.setEnabled(False)
            if hasattr(self, '_id_btn'):
                self._id_btn.setEnabled(False)
            self._sel_lbl.setText('Select a user')
            self._role_cb.setEnabled(False)
            for cb in self._chks.values():
                cb.setEnabled(False); cb.setChecked(False)
            self._set_perms_dimmed(True)
    def _on_sel(self, idx):
        uname=self._tbl.item(idx.row(),0)
        if not uname: return
        u=next((x for x in self.users if x['username']==uname.text()), None)
        if not u: return
        self._uid=u['id']; self._sel_lbl.setText(f"Editing: {u.get('public_name') or u.get('username')}")
        self._role_cb.set_value(u.get('role','cashier')); self._role_cb.setEnabled(True)
        perms=json.loads(u.get('tab_permissions') or '[]')
        sel_role = u.get('role', 'cashier')
        for tid,cb in self._chks.items():
            cb.setChecked(tid in perms)
            if tid in ('security', 'license'):
                cb.setEnabled(is_superadmin_role(sel_role))
            else:
                cb.setEnabled(True)
        for b in (self._save_btn,self._cap_btn,self._disc_btn,self._id_btn,self._pw_btn,self._tog_btn): b.setEnabled(True)
        cap = u.get('discount_max_pct')
        self._disc_btn.setText('Discount limit: none' if cap in (None, '') else f'Discount limit: {float(cap):g}%')
        self._tog_btn.setText('Deactivate' if u.get('is_active',1) else 'Activate')
        self._set_perms_dimmed(False)
        if hasattr(self, '_perms_hint'):
            self._perms_hint.setText(
                f'Editing access for {u.get("public_name") or u.get("username")}. '
                'Save to apply role and tab changes.')
            self._perms_hint.show()

    def _set_perms_dimmed(self, dimmed: bool):
        """Visually mute the whole permissions panel until a user is selected."""
        try:
            host = getattr(self, '_chk_host', None)
            if host is not None:
                host.setEnabled(not dimmed)
                host.setStyleSheet(
                    f"QWidget#adminChkHost {{ background:transparent; }}"
                    if not dimmed else
                    f"QWidget#adminChkHost {{ background:transparent; }}"
                    f"QWidget#adminChkHost QCheckBox {{ color:{C['muted']}; }}")
            if hasattr(self, '_role_cb'):
                self._role_cb.setEnabled(not dimmed and bool(self._uid))
            if hasattr(self, '_sel_lbl'):
                self._sel_lbl.setStyleSheet(
                    f"color:{C['text2'] if dimmed else C['text']}; font-size:13px; "
                    f"background:transparent;")
        except Exception:
            pass

    def _on_role_preset(self, role: str = None):
        """When role changes, apply the standard tab set for that role."""
        if not self._uid:
            return
        role = role or self._role_cb.current_value() or 'cashier'
        preset = set(default_tab_permissions(role))
        for tid, cb in self._chks.items():
            if tid in ('security', 'license'):
                cb.setEnabled(is_superadmin_role(role))
            cb.setChecked(tid in preset)

    def _save_perms(self):
        if not self._uid: return
        actor_role = self.user.get('user', {}).get('role', '')
        new_role = self._role_cb.current_value() or self._role_cb.currentText()
        if not can_assign_role(actor_role, new_role):
            QMessageBox.warning(self, 'Not Allowed',
                'Only the shop owner (Super Admin) can assign the Super Admin role.')
            return
        perms=[tid for tid,cb in self._chks.items() if cb.isChecked()]
        if new_role == 'admin' and 'security' in perms:
            perms = [t for t in perms if t not in ('security', 'license')]
        payload = {'role': new_role, 'tab_permissions': perms}
        current = next((item for item in self.users if item.get('id') == self._uid), {})
        if new_role == 'superadmin' or (current.get('role') == 'superadmin' and new_role != 'superadmin'):
            password, ok = QInputDialog.getText(
                self, 'Confirm', 'Re-enter your password to change a Super Admin:', QLineEdit.Password)
            if not ok:
                return
            payload['current_password'] = password
        res=self.api.update_user(self._uid, payload)
        if res and res.get('success'):
            from desktop.utils.quiet_ui import action_ok
            action_ok(self, 'Permissions updated.')
            self.refresh()
            return
        from desktop.utils.quiet_ui import action_fail
        action_fail(self, (res or {}).get('error') or 'The permissions were not saved.')

    def _capabilities(self):
        if not self._uid:
            return
        user = next((item for item in self.users if item.get('id') == self._uid), None)
        if not user:
            return
        actor = (self.user.get('user') or self.user or {})
        if int(user.get('id') or 0) == int(actor.get('id') or 0):
            QMessageBox.warning(self, 'Capabilities', 'You cannot change your own permissions.')
            return
        if is_superadmin_role(user.get('role')):
            QMessageBox.information(
                self, 'Capabilities',
                'Super Admin keeps full management access. Change the role if this person should have less.',
            )
            return
        dlg = _CapabilityDialog(self, user)
        if dlg.exec_() != QDialog.Accepted:
            return
        res = self.api.update_user(self._uid, dlg.payload())
        if res and res.get('success'):
            from desktop.utils.quiet_ui import action_ok
            action_ok(self, 'Capabilities updated. They apply on the next action.')
            self.refresh()
            return
        from desktop.utils.quiet_ui import action_fail
        action_fail(self, (res or {}).get('error') or 'The permissions were not saved.')

    def _discount_limit(self):
        """Set one person's discount cap. Other people in the same role keep theirs."""
        if not self._uid:
            return
        user = next((item for item in self.users if item.get('id') == self._uid), None)
        if not user:
            return
        actor = (self.user.get('user') or self.user or {})
        if int(user.get('id') or 0) == int(actor.get('id') or 0):
            QMessageBox.warning(self, 'Discount limit', 'You cannot change your own discount limit.')
            return
        if is_superadmin_role(user.get('role')):
            QMessageBox.information(self, 'Discount limit', 'Super Admin has no discount limit.')
            return
        current = user.get('discount_max_pct')
        text, ok = QInputDialog.getText(
            self, 'Discount limit',
            'Largest discount this person may give, as a percent of the sale (0 to 100).\n'
            'Leave blank for no limit.',
            text='' if current in (None, '') else f'{float(current):g}',
        )
        if not ok:
            return
        text = (text or '').strip().replace('%', '')
        res = self.api.update_user(self._uid, {'discount_max_pct': text if text else None})
        if res and res.get('success'):
            from desktop.utils.quiet_ui import action_ok
            action_ok(self, 'Discount limit updated.')
            self.refresh()
            return
        from desktop.utils.quiet_ui import action_fail
        action_fail(self, (res or {}).get('error') or 'The limit was not saved.')

    def _reset_pw(self):
        if not self._uid: return
        pw,ok=QInputDialog.getText(self,'Reset Password','New password:',QLineEdit.Password)
        if ok and len(pw)>=6:
            res=self.api.update_user(self._uid,{'password':pw})
            if res and res.get('success'):
                from desktop.utils.quiet_ui import action_ok
                action_ok(self, 'Password reset.')
            else:
                from desktop.utils.quiet_ui import action_fail
                action_fail(self, (res or {}).get('error') or 'The password was not reset.')
    def _toggle(self):
        if not self._uid: return
        if not require_permission(self.user, 'users.delete', self):
            return
        u=next((x for x in self.users if x['id']==self._uid),None)
        if not u: return
        actor = (self.user.get('user') or self.user or {})
        if int(u.get('id') or 0) == int(actor.get('id') or 0):
            QMessageBox.warning(self, 'Not Allowed', 'You cannot deactivate your own account.')
            return
        turning_off = bool(u.get('is_active', 1))
        payload = {'is_active': 0 if turning_off else 1}
        if u.get('role') == 'superadmin':
            password, ok = QInputDialog.getText(
                self, 'Confirm', 'Re-enter your password to change a Super Admin:', QLineEdit.Password)
            if not ok:
                return
            payload['current_password'] = password
        res = self.api.update_user(self._uid, payload)
        if res and res.get('success'):
            self.refresh()
            return
        QMessageBox.warning(
            self, 'Not Allowed',
            (res or {}).get('error') or 'This account was not changed.')
    def _edit_identity(self):
        if not self._uid:
            return
        user = next((item for item in self.users if item.get('id') == self._uid), None)
        if not user:
            return
        dlg = _IdentityDlg(self, user)
        if dlg.exec_() != QDialog.Accepted:
            return
        res = self.api.update_user(self._uid, dlg.data())
        if res and res.get('success'):
            self.refresh()
            return
        QMessageBox.warning(self, 'Identity', (res or {}).get('error') or 'The name was not saved.')

    def _add(self):
        dlg=_NewUserDlg(self)
        if dlg.exec_()==QDialog.Accepted:
            res=self.api.create_user(dlg.data())
            if res and res.get('success'):
                from desktop.utils.quiet_ui import action_ok
                action_ok(self, 'Account created.')
                self.refresh()
            else:
                err = (res or {}).get('error') or 'Failed. Username may already exist.'
                from desktop.utils.quiet_ui import action_fail
                action_fail(self, err)
    def _load_audit(self):
        try:
            if not self.api.can_view_audit():
                self._audit.setRowCount(0)
                return
            logs=self.api.get_audit_log() or []; self._audit.setRowCount(0)
            for i,l in enumerate(logs[:50]):
                self._audit.insertRow(i)
                who = l.get('actor_display_name') or l.get('username') or ''
                role_then = l.get('role_at_event') or ''
                values = [(l.get('created_at') or '')[:19],
                          f"{who} · {role_then}" if role_then else who,
                          l.get('action',''), l.get('module',''), l.get('details','')]
                for j, v in enumerate(values):
                    cell = tbl_item(str(v))
                    if j == 0:
                        cell.setData(Qt.UserRole, dict(l))
                    self._audit.setItem(i, j, cell)
        except Exception:
            pass

    def _open_audit(self, row, _col):
        item = self._audit.item(row, 0)
        payload = item.data(Qt.UserRole) if item is not None else None
        if not payload:
            return
        from backend.audit_detail import describe_event
        event = describe_event(payload)
        changes = event['changes'] or [{'field': '—', 'before': 'Not recorded', 'after': 'Not recorded'}]
        text = "\n".join([
            f"Event {event['id']}: {event['action']}",
            f"User: {event['username']}",
            f"Recorded: {event['recorded_at']}",
            event['details'],
            "",
            "Before and after",
            *[f"{c['field']}: {c['before']} -> {c['after']}" for c in changes],
        ])
        QMessageBox.information(self, 'Audit event', text)

class _CapabilityDialog(QDialog):
    def __init__(self, parent, user):
        super().__init__(parent)
        from desktop.utils.capability_modes import screen_for
        from desktop.utils.security import user_permission_rows
        self.setWindowTitle('Capabilities')
        self.resize(760, 680)
        self.setMinimumSize(560, 480)
        from desktop.utils.theme import apply_themed_dialog
        apply_themed_dialog(self)
        self._role = user.get('role') or 'cashier'
        self._tabs = {}
        self._modes = {}
        screen = screen_for(user)
        sources = {
            row['key']: row['source']
            for row in user_permission_rows(
                user.get('role'), user.get('permission_grants'), user.get('permission_denials'),
            )
        }
        lay = QVBoxLayout(self)
        title = QLabel(f"{user.get('full_name') or user.get('username')} · {role_display_name(self._role)}")
        title.setStyleSheet('font-size:16px; font-weight:800;')
        title.setWordWrap(True)
        lay.addWidget(title)
        note = QLabel(
            'Tick a tab to show it. Inside an open tab, each activity is Direct, '
            'Admin PIN, Request approval, or Admin PIN or Request (enter a Super Admin PIN '
            'to run now, or send to Requests for approval). Saving changes this person only. '
            'Other people in the same role are not changed, and the role default stays in place.'
        )
        note.setWordWrap(True)
        lay.addWidget(note)
        host = QWidget()
        form = QVBoxLayout(host)
        form.setContentsMargins(0, 0, 0, 0)
        for section in screen.get('tabs') or []:
            tab = section['tab']
            box = QCheckBox(tab.replace('_', ' ').title())
            box.setChecked(bool(section.get('enabled')))
            box.setStyleSheet('font-weight:700;')
            form.addWidget(box)
            self._tabs[tab] = box
            for item in section.get('activities') or []:
                row = QHBoxLayout()
                label = QLabel(f"{item['label']} — {sources.get(item['key'], 'Role default')}")
                label.setWordWrap(True)
                choice = QComboBox()
                choice.addItem('Direct', 'direct')
                choice.addItem('Admin PIN', 'admin_pin')
                choice.addItem('Request approval', 'request')
                choice.addItem('Admin PIN or Request', 'pin_or_request')
                choice.setItemData(
                    3, 'Enter a Super Admin PIN to run now, or send to Requests for approval',
                    Qt.ToolTipRole,
                )
                current = choice.findData(item.get('mode') or 'request')
                if current >= 0:
                    choice.setCurrentIndex(current)
                if item.get('locked_direct'):
                    direct = choice.model().index(0, 0)
                    choice.model().setData(direct, 0, Qt.UserRole - 1)
                row.addWidget(label, 1)
                row.addWidget(choice)
                form.addLayout(row)
                self._modes[item['key']] = choice
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)
        row = QHBoxLayout()
        cancel = QPushButton('Cancel')
        cancel.clicked.connect(self.reject)
        save = QPushButton('Save capabilities')
        save.clicked.connect(self._save)
        row.addStretch(1)
        row.addWidget(cancel)
        row.addWidget(save)
        lay.addLayout(row)

    def _save(self):
        self._payload = {
            'tab_permissions': [tab for tab, box in self._tabs.items() if box.isChecked()],
            'permission_modes': {
                key: choice.currentData() for key, choice in self._modes.items()
            },
        }
        self.accept()

    def payload(self):
        return getattr(self, '_payload', {'tab_permissions': [], 'permission_modes': {}})


class _IdentityDlg(QDialog):
    """Edit the person's names. The display name is generated from those names."""

    def __init__(self, parent, user: dict):
        super().__init__(parent)
        self.setWindowTitle('Edit identity')
        self.setFixedWidth(440)
        from desktop.utils.theme import apply_themed_dialog
        apply_themed_dialog(self)
        self._user = user
        lay = QFormLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(12)
        self.first = QLineEdit(user.get('first_name') or '')
        self.middle = QLineEdit(user.get('middle_name') or '')
        self.surname = QLineEdit(user.get('surname') or '')
        self.phone = QLineEdit(user.get('phone') or '')
        self.email = QLineEdit(user.get('email') or '')
        self.username = QLineEdit(user.get('username') or '')
        self.format = Select()
        self.format.set_items([
            ('First name Surname', 'given_surname'),
            ('Surname First name', 'surname_given'),
            ('First Middle Surname', 'given_middle_surname'),
        ])
        self.format.set_value(user.get('name_format') or 'given_surname')
        for widget in (self.first, self.middle, self.surname, self.phone, self.email, self.username):
            widget.setMinimumHeight(40)
        self.format.setMinimumHeight(40)
        for label, widget in (
            ('First name *', self.first),
            ('Middle name', self.middle),
            ('Surname *', self.surname),
            ('Display format', self.format),
            ('Username *', self.username),
            ('Email', self.email),
            ('Phone', self.phone),
        ):
            caption = QLabel(label)
            caption.setStyleSheet(f"color:{C['text2']}; font-size:13.5px;")
            lay.addRow(caption, widget)
        buttons = QHBoxLayout()
        save = PrimaryBtn('Save', 42)
        save.clicked.connect(self._val)
        cancel = SecondaryBtn('Cancel', 42)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        buttons.addWidget(save)
        lay.addRow(buttons)

    def _val(self):
        if not self.first.text().strip() or not self.surname.text().strip():
            QMessageBox.warning(self, 'Required', 'First name and surname are required.')
            return
        if not self.username.text().strip():
            QMessageBox.warning(self, 'Required', 'Username is required.')
            return
        self.accept()

    def data(self):
        return {
            'first_name': self.first.text().strip(),
            'middle_name': self.middle.text().strip(),
            'surname': self.surname.text().strip(),
            'name_format': self.format.current_value() or 'given_surname',
            'username': self.username.text().strip(),
            'email': self.email.text().strip(),
            'phone': self.phone.text().strip(),
        }


class _NewUserDlg(QDialog):
    def __init__(self, parent):
        super().__init__(parent); self.setWindowTitle('New User'); self.setFixedWidth(440)
        from desktop.utils.theme import apply_themed_dialog
        apply_themed_dialog(self)
        lay=QFormLayout(self); lay.setContentsMargins(22,20,22,20); lay.setSpacing(12)
        self.uname=QLineEdit(); self.uname.setMinimumHeight(40)
        self.first=QLineEdit(); self.first.setMinimumHeight(40)
        self.middle=QLineEdit(); self.middle.setMinimumHeight(40)
        self.surname=QLineEdit(); self.surname.setMinimumHeight(40)
        self.email=QLineEdit(); self.email.setMinimumHeight(40)
        self.phone=QLineEdit(); self.phone.setMinimumHeight(40)
        self.pw=QLineEdit(); self.pw.setEchoMode(QLineEdit.Password); self.pw.setMinimumHeight(40)
        self.confirm=QLineEdit(); self.confirm.setEchoMode(QLineEdit.Password); self.confirm.setMinimumHeight(40)
        self.confirm.setPlaceholderText('Required when the role is Super Admin')
        self.format=Select()
        self.format.set_items([
            ('First name Surname', 'given_surname'),
            ('Surname First name', 'surname_given'),
            ('First Middle Surname', 'given_middle_surname'),
        ])
        self.format.setMinimumHeight(40)
        self.role=Select()
        roles = list(USER_ROLES)
        if not is_superadmin_role(parent.user.get('user',{}).get('role','')):
            roles = [r for r in roles if r != 'superadmin']
        self.role.set_items([(USER_ROLE_LABELS.get(r, r), r) for r in roles])
        self.role.setMinimumHeight(40)
        self.role.currentIndexChanged.connect(lambda *_: self._show_role_hint())
        self._hint = QLabel('')
        self._hint.setWordWrap(True)
        self._hint.setStyleSheet(f"color:{C['muted']}; font-size:11px;")
        for lbl,w in [
            ('First name *', self.first), ('Middle name', self.middle), ('Surname *', self.surname),
            ('Display format', self.format), ('Username *', self.uname), ('Email', self.email),
            ('Phone', self.phone), ('Password *', self.pw), ('Your password', self.confirm),
            ('Role', self.role),
        ]:
            l=QLabel(lbl); l.setStyleSheet(f"color:{C['text2']}; font-size:13.5px;"); lay.addRow(l,w)
        lay.addRow(self._hint)
        self._show_role_hint()
        btn_row = QHBoxLayout()
        save_btn   = PrimaryBtn('Save', 42);   save_btn.clicked.connect(self._val)
        cancel_btn = SecondaryBtn('Cancel', 42); cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn); btn_row.addWidget(save_btn)
        lay.addRow(btn_row)
    def _val(self):
        if not self.first.text().strip() or not self.surname.text().strip():
            QMessageBox.warning(self,'Required','First name and surname are required.'); return
        if not self.uname.text().strip(): QMessageBox.warning(self,'Required','Username required.'); return
        if len(self.pw.text())<6: QMessageBox.warning(self,'Weak','Min 6 chars.'); return
        if (self.role.current_value() or '') == 'superadmin' and not self.confirm.text():
            QMessageBox.warning(self,'Required','Re-enter your password to create a Super Admin.'); return
        self.accept()
    def _show_role_hint(self, role=None):
        role = role or self.role.current_value() or 'cashier'
        hints = {
            'superadmin': 'This person gets their own Super Admin sign-in. Re-enter your password.',
            'admin': 'Shop manager — users, settings, reports. No Security or license.',
            'manager': 'Supervises sales and stock info. Cannot change users or security.',
            'cashier': 'Point of sale only.',
            'viewer': 'Read-only reports.',
        }
        self._hint.setText(hints.get(role, ''))

    def data(self):
        r=self.role.current_value() or 'cashier'
        payload = {
            'username': self.uname.text().strip(),
            'first_name': self.first.text().strip(),
            'middle_name': self.middle.text().strip(),
            'surname': self.surname.text().strip(),
            'name_format': self.format.current_value() or 'given_surname',
            'email': self.email.text().strip(),
            'phone': self.phone.text().strip(),
            'password': self.pw.text(),
            'role': r,
            'tab_permissions': default_tab_permissions(r),
        }
        if self.confirm.text():
            payload['current_password'] = self.confirm.text()
        return payload
