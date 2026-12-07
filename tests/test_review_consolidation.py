"""审批与指导只有一处入口：常驻节点检查器的「指导与复核」分区。

回归点：
1. 索引页不再有独立的「审批与指导」导航视图，也没有独立的审阅容器；
2. 面板挂点在检查器分区里，而不是另开一块全宽工作台；
3. 节点详情仍保留三分区，且面板 DOM 复用（有 attach/enable/pendingCard）；
4. 行为轨迹不再搬动审批面板 DOM；
5. 离线 DOM 驱动验证面板渲染与决策载荷。
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent.parent
NEXT = ROOT / "static" / "next"


class ReviewConsolidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = (NEXT / "index.html").read_text(encoding="utf-8")
        cls.app = (NEXT / "app.js").read_text(encoding="utf-8")
        cls.board = (NEXT / "workflow-board.js").read_text(encoding="utf-8")
        cls.trace = (NEXT / "session-trace.js").read_text(encoding="utf-8")
        cls.css = (NEXT / "refined.css").read_text(encoding="utf-8")

    def test_no_second_approval_view_in_navigation(self) -> None:
        self.assertNotIn('data-view="review"', self.html)
        self.assertNotIn('id="nav-tab-review"', self.html)
        self.assertNotIn('id="review-pending-dot"', self.html)
        self.assertNotIn('id="review-workbench"', self.html)
        # 主视图只剩画布 / 轨迹 / 谱系
        for view in ('canvas', 'trace', 'family'):
            self.assertIn(f'data-view="{view}"', self.html)

    def test_app_has_no_review_route(self) -> None:
        self.assertNotIn("switchView('review')", self.app)
        self.assertNotIn('navView===\'review\'', self.app)
        self.assertNotIn("navView==='review'", self.app)
        # 审批 CTA 改为选中待审批节点，落在画布详情里
        self.assertIn("function openPendingReview()", self.app)
        self.assertIn("workflowBoard.pendingCard()", self.app)

    def test_panel_mounted_into_guidance_pane(self) -> None:
        self.assertIn("workflowBoard.attach(guidePane)", self.app)
        self.assertIn("const guidePane=el('div',undefined,'node-inspector-pane')", self.app)
        self.assertIn("'指导与复核'", self.app)
        self.assertIn('id="workflow-review-home"', self.html)
        self.assertIn("attach(host)", self.board)
        self.assertIn("if (target && review.parentNode !== target) target.append(review);", self.board)

    def test_panel_reuses_original_guidance_markup(self) -> None:
        # 原版 HumanLoop 的指导排版与按钮文案保留
        for needle in (
            'guidance-history-heading', 'card-guidance-item', 'guidance-document-summary',
            'guidance-revoke', 'guidance-editor-tabs', 'guidance-replan-group',
            "'直接放行'", "'指导 → 重规划后执行'", "'指导 → 重规划后复核'", "'终止'",
        ):
            self.assertIn(needle, self.board, needle)
        # 下一次执行 / 长期规划 双输入
        self.assertIn("'下一次执行'", self.board)
        self.assertIn("'长期规划'", self.board)

    def test_trace_view_no_longer_steals_panel(self) -> None:
        self.assertNotIn('controlHomes', self.trace)
        self.assertNotIn("document.querySelectorAll('.inspector>.workflow-review')", self.trace)

    def test_no_duplicate_panel_css(self) -> None:
        self.assertEqual(self.css.count('.card-bp-tag.is-calm{'), 1)
        self.assertNotIn('.review-workbench{', self.css)
        self.assertNotIn('.workflow-review-panel{', self.css)
        self.assertNotIn('.review-columns{', self.css)

    def test_offline_dom_driver(self) -> None:
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        driver = ROOT / 'tests' / 'review_consolidation_dom.cjs'
        proc = subprocess.run([node, str(driver)], cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
        report = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(report['ok'])
        self.assertEqual(report['measured']['decision_buttons'], 4)
        self.assertEqual(report['measured']['guidance_inputs'], 2)
        self.assertEqual(report['measured']['panel_copies'], 1)
        self.assertEqual(report['measured']['decide_payload']['checkpoint_id'], 'C02')
        self.assertEqual(report['measured']['decide_payload']['plan_revision'], 2)
        self.assertEqual(report['measured']['decide_payload']['action'], 'continue')

    def test_all_frontend_scripts_parse(self) -> None:
        node = shutil.which('node')
        if not node:
            self.skipTest('node unavailable')
        for path in sorted(NEXT.glob('*.js')):
            chk = subprocess.run([node, '--check', str(path)], capture_output=True, text=True)
            self.assertEqual(chk.returncode, 0, msg=f'{path.name}: {chk.stderr}')


if __name__ == '__main__':
    unittest.main()
