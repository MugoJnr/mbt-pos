"""Main sales screen at 1024x768, 1280x720, 1366x768 and 1920x1080 (and 125%/150%
scaling): Complete Sale visible, no button outside the window, every button wired."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MainScreenMatrixTests(unittest.TestCase):
    def _run(self, scale: str) -> dict:
        out = tempfile.mkdtemp(prefix='mbt-matrix-')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_SCALE_FACTOR=scale)
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'scripts' / 'qa_main_screen_matrix.py'), out],
            cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=240,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout[-3000:] + proc.stderr[-3000:])
        return json.loads((Path(out) / f'report_scale{scale}.json').read_text())

    def test_every_size_at_100_percent(self):
        report = self._run('1')
        self.assertEqual(len(report['results']), 12)
        for row in report['results']:
            self.assertTrue(row['charge_visible'], row)
            self.assertEqual(row['clipped'], [], row)
            self.assertEqual(row['unwired'], [], row)
            self.assertEqual(row['text_cut'], [], row)

    def test_high_dpi_scaling_keeps_checkout_reachable(self):
        for scale in ('1.25', '1.5'):
            for row in self._run(scale)['results']:
                self.assertTrue(row['charge_visible'], row)
                self.assertEqual(row['clipped'], [], row)
                self.assertEqual(row['unwired'], [], row)

    def test_sale_options_and_layout_name_fit_on_small_screen(self):
        from PyQt5.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from desktop.pos.checkout_pro_chrome import SaleTypeGroup
        group = SaleTypeGroup()
        group.set_grid(2)
        app.processEvents()
        # Two rows of radios plus the header must fit in the reserved height.
        rows_need = group._root.sizeHint().height()
        self.assertGreaterEqual(group.minimumHeight(), rows_need - 1)
        group.set_horizontal(True)
        self.assertGreater(group.minimumHeight(), 0)


if __name__ == '__main__':
    unittest.main()
