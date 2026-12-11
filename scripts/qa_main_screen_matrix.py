"""Main sales screen at common shop screen sizes: every button present, visible,
not clipped, and wired. Saves a screenshot per size.

Run offscreen against a throwaway shop:
  QT_QPA_PLATFORM=offscreen python scripts/qa_main_screen_matrix.py OUT_DIR [scale]
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SIZES = ((1024, 768), (1280, 720), (1366, 768), (1920, 1080))
LAYOUTS = ('checkout_pro', 'retail_classic', 'product_explorer')


def _visible_clipped(w):
    """True when a visible widget sticks out of the window or its parent."""
    from PyQt5.QtCore import QPoint
    if not w.isVisible() or w.width() <= 0 or w.height() <= 0:
        return False
    top = w.window()
    tl = w.mapTo(top, QPoint(0, 0))
    br = w.mapTo(top, QPoint(w.width() - 1, w.height() - 1))
    r = top.rect()
    if tl.x() < -2 or tl.y() < -2 or br.x() > r.right() + 2 or br.y() > r.bottom() + 2:
        # Inside a scroll area that is fine: the user scrolls to it.
        p = w.parentWidget()
        from PyQt5.QtWidgets import QAbstractScrollArea
        while p is not None:
            if isinstance(p, QAbstractScrollArea):
                return False
            p = p.parentWidget()
        return True
    return False


def _text_clipped(b):
    """Button text wider than the button (Qt elides nothing on QPushButton)."""
    txt = (b.text() or '').replace('&', '')
    if not txt or not b.isVisible():
        return False
    fm = b.fontMetrics()
    need = max(fm.horizontalAdvance(line) for line in txt.split('\n'))
    icon = b.iconSize().width() + 4 if not b.icon().isNull() else 0
    return need + icon > b.width() + 6


def _label_cut(lbl):
    """A one-line label whose text needs more room than it has."""
    try:
        if not lbl.isVisible() or lbl.wordWrap() or not lbl.text().strip():
            return False
        if lbl.textFormat() == 1 or '<' in lbl.text():  # rich text sizes itself
            return False
        if not lbl.pixmap() is None and not lbl.pixmap().isNull():
            return False
        fm = lbl.fontMetrics()
        need = max(fm.horizontalAdvance(t) for t in lbl.text().split('\n'))
        m = lbl.contentsMargins()
        return need + m.left() + m.right() > lbl.width() + 3
    except Exception:
        return False


def _in_scroll(w):
    from PyQt5.QtWidgets import QAbstractScrollArea
    p = w.parentWidget()
    while p is not None:
        if isinstance(p, QAbstractScrollArea):
            return p
        p = p.parentWidget()
    return None


def _below_fold(w):
    """Inside a scroll area but outside what it shows right now."""
    from PyQt5.QtCore import QPoint, QRect
    sa = _in_scroll(w)
    if sa is None:
        return None
    vp = sa.viewport()
    tl = w.mapTo(vp, QPoint(0, 0))
    r = QRect(tl, w.size())
    return sa if not vp.rect().contains(r.adjusted(2, 2, -2, -2)) else None


def _overlaps(root):
    """Visible sibling widgets that sit on top of each other."""
    from PyQt5.QtWidgets import QWidget, QAbstractScrollArea, QScrollBar
    hits = []
    for parent in [root] + root.findChildren(QWidget):
        if not parent.isVisible() or isinstance(parent, QAbstractScrollArea):
            continue
        kids = [c for c in parent.children() if isinstance(c, QWidget) and c.isVisible()
                and not c.isWindow() and not isinstance(c, QScrollBar)
                and c.width() > 4 and c.height() > 4]
        for i, a in enumerate(kids):
            for b in kids[i + 1:]:
                inter = a.geometry().intersected(b.geometry())
                if inter.width() > 3 and inter.height() > 3:
                    name = lambda w: (getattr(w, 'text', lambda: '')() or w.objectName()
                                      or type(w).__name__)
                    hits.append(f'{name(a)} / {name(b)}')
    return hits


def main() -> int:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else 'screens')
    out.mkdir(parents=True, exist_ok=True)
    tag = os.environ.get('QT_SCALE_FACTOR', '1')
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    for key in ('MBT_DATA_ROOT', 'APPDATA', 'LOCALAPPDATA', 'PROGRAMDATA'):
        os.environ[key] = tmp.name
    os.environ['MBT_TEST_INSTANCE'] = '1'
    db_path = os.path.join(tmp.name, 'qa.db')
    patches = [patch('mbt_paths.get_db_path', return_value=db_path),
               patch('desktop.utils.api_client.get_db_path', return_value=db_path)]
    for p in patches:
        p.start()
    from PyQt5.QtWidgets import QApplication, QPushButton, QToolButton, QMainWindow, QLabel
    app = QApplication.instance() or QApplication(sys.argv)
    try:
        from desktop.utils.theme import ThemeManager
        app.setStyleSheet(ThemeManager.apply(os.environ.get('QA_LIGHT') == '1', force=True))
    except Exception as exc:
        print('theme not applied', exc)
    import desktop.utils.api_client as ac
    ac._SCHEMA_READY = False
    db = ac._db()
    db.execute("INSERT INTO users (username, password_hash, role, full_name, is_active) VALUES (?,?,?,?,1)",
               ('owner', ac._hash_pw('qa-only-pass'), 'superadmin', 'QA Owner'))
    db.commit()
    uid = db.execute("SELECT id FROM users WHERE username='owner'").fetchone()[0]
    db.close()
    api = ac.APIClient()
    api._user_id, api._username, api._role = uid, 'owner', 'superadmin'
    for i in range(1, 13):
        api.create_product({'name': f'Product {i}', 'sku': f'P-{i}', 'price': 100 + i,
                            'cost_price': 50, 'stock': 20, 'category': 'General'})
    from desktop.tabs.sales_tab import SalesTab
    report = {'scale': tag, 'results': []}
    failures = []
    for layout in LAYOUTS:
        win = QMainWindow()
        tab = SalesTab(api, {'id': uid, 'username': 'owner', 'role': 'superadmin', 'full_name': 'QA Owner'},
                       db_path, lambda: {})
        win.setCentralWidget(tab)
        tab.set_checkout_layout(layout)
        tab.refresh() if hasattr(tab, 'refresh') else None
        app.processEvents()
        tab.products = api.get_products() if hasattr(api, 'get_products') else []
        try:
            tab._filter(defer=False)
        except Exception:
            pass
        tab.cart = [{'product_id': 1, 'product_name': 'Product 1', 'sku': 'P-1', 'category': 'General',
                     'quantity': 2, 'unit_price': 101, 'discount': 0, 'total': 202, 'unit': 'pcs'}]
        tab._refresh_cart()
        for w, h in SIZES:
            sf = float(tag or 1)
            win.resize(int(w / sf), int(h / sf))
            win.show()
            for _ in range(4):
                app.processEvents()
            buttons = [b for b in win.findChildren((QPushButton, QToolButton))]
            vis = [b for b in buttons if b.isVisible()]
            clipped = [b.text() or b.objectName() or b.toolTip() for b in vis if _visible_clipped(b)]
            text_cut = [b.text() for b in vis if isinstance(b, QPushButton) and _text_clipped(b)]
            unwired = []
            for b in vis:
                try:
                    if b.receivers(b.clicked) == 0 and b.menu() is None and not b.isCheckable():
                        unwired.append(b.text() or b.objectName() or b.toolTip())
                except Exception:
                    pass
            rail = getattr(tab, '_actions_body_scroll', None)
            strip = getattr(tab, '_pro_action_strip', None)
            strip_on = bool(strip is not None and strip.isVisible())
            tiles = getattr(tab, '_quick_action_tiles', None) or {}
            tile_ids = {id(t) for t in tiles.values()}
            for nm in ('_clr_btn', '_hold_btn', '_resume_btn', '_prv_btn', '_reprint_btn',
                       '_void_btn', '_returns_help_btn'):
                if getattr(tab, nm, None) is not None:
                    tile_ids.add(id(getattr(tab, nm)))
            needs_scroll, in_menu = [], []
            for b in vis:
                sa = _below_fold(b)
                if sa is None:
                    continue
                if sa is getattr(tab, '_cart_list', None) or _in_scroll(sa) is not None:
                    continue
                label = b.text() or b.objectName() or b.toolTip()
                if sa is rail and id(b) in tile_ids and strip_on:
                    in_menu.append(label)  # listed in the pinned More actions menu
                else:
                    needs_scroll.append(label)
            def _shown(key):
                t = tiles.get(key)
                if t is not None and t.isVisible() and _below_fold(t) is None:
                    return True
                sb = (getattr(strip, '_btns', {}) or {}).get(key) if strip_on else None
                return bool(sb is not None and sb.isVisible())
            hold_clear = (layout != 'checkout_pro') or (_shown('_hold_sale') and _shown('_clear'))
            labels = [l for l in win.findChildren(QLabel) if _label_cut(l) and _below_fold(l) is None]
            label_cut = [l.text()[:40] for l in labels]
            overlaps = _overlaps(win)
            name = f'main_{layout}_{w}x{h}_scale{tag}.png'
            win.grab().save(str(out / name))
            row = {'layout': layout, 'size': f'{w}x{h}', 'buttons': len(buttons), 'visible': len(vis),
                   'clipped': clipped, 'text_cut': text_cut, 'unwired': unwired, 'shot': name,
                   'needs_scroll': needs_scroll, 'in_more_menu': in_menu,
                   'hold_clear_visible': hold_clear, 'label_cut': label_cut, 'overlaps': overlaps,
                   'charge_visible': bool(getattr(tab, '_charge_btn', None) and tab._charge_btn.isVisible())}
            report['results'].append(row)
            # Hard failures. needs_scroll, label_cut and overlaps are reported in
            # the JSON and asserted per case in tests/test_main_screen_matrix_3_1_109.py.
            if clipped or not row['charge_visible'] or not hold_clear:
                failures.append(row)
        win.close()
        win.deleteLater()
        app.processEvents()
    (out / f'report_scale{tag}.json').write_text(json.dumps(report, indent=1))
    for row in report['results']:
        print(row['layout'], row['size'], 'vis', row['visible'], 'clipped', row['clipped'][:5],
              'textcut', row['text_cut'][:5], 'unwired', row['unwired'][:5], 'charge', row['charge_visible'],
              '\n   scroll', row['needs_scroll'][:6], 'menu', len(row['in_more_menu']),
              'holdclear', row['hold_clear_visible'], 'labelcut', row['label_cut'][:6],
              'overlap', row['overlaps'][:6])
    for p in patches:
        p.stop()
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
