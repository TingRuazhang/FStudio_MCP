"""对照逐对检查的结果，并用几何比较次数验证稀疏布局的剪枝效果。"""
import importlib.util
import json
from pathlib import Path
import random
import unittest
from unittest.mock import patch


script = Path(__file__).resolve().parents[1] / 'skills/fstudio-skills/scripts/check_layout.py'
spec = importlib.util.spec_from_file_location('check_layout', script)
layout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(layout)


def snapshot(rects):
    items = [dict(index=i, name=f'item{i}', uuid=f'uuid{i}',
                  bounds=dict(zip(('x', 'y', 'width', 'height'), rect)))
             for i, rect in enumerate(rects)]
    return dict(page=dict(uuid='p', width=1920, height=1080), scope='active_page_top_level_only',
                total_count=len(items), matched_count=len(items), offset=0, next_offset=None, items=items)


def reference(items, tolerance, min_gap=None):
    issues = []
    for i, first in enumerate(items):
        for second in items[i + 1:]:
            matched, gx, gy = layout._rects_overlap(first['bounds'], second['bounds'], min_gap or 0, tolerance)
            if matched:
                issue = dict(code='overlap', name=[first['name'], second['name']],
                             gap_x=round(gx, 2), gap_y=round(gy, 2))
                if min_gap is not None:
                    issue['min_gap'] = min_gap
                issues.append(issue)
    return issues


class LayoutPerformanceTests(unittest.TestCase):
    def test_text_and_structured_stdio_wrappers_match_raw_snapshot(self):
        snap = snapshot([(0, 0, 20, 20)])
        expected = layout.auto_audit([snap])
        block = {'type': 'text', 'text': json.dumps(snap)}
        for result in ({'content': [block]}, {'content': [block], 'structuredContent': snap}):
            self.assertEqual(layout.auto_audit([result]), expected)
            self.assertEqual(layout.auto_audit([{'jsonrpc': '2.0', 'result': result}]), expected)
        for failure in ({'content': [block], 'isError': True}, {'content': [block, block]},
                        {'jsonrpc': '2.0', 'error': {'code': -32602}}):
            with self.assertRaises(ValueError):
                layout.auto_audit([failure])

    def compare_reports(self, rects, tolerance, min_gap):
        snap = snapshot(rects)
        items = snap['items']
        audit = layout.auto_audit([snap], tolerance=tolerance, check_overlaps=True)
        self.assertEqual(audit['issues'], reference(items, tolerance))
        # 规则内名称的顺序与快照相反，验证输出依照调用者给出的顺序。
        selected = items[::-1]
        rule = dict(names=[item['name'] for item in selected], min_gap=min_gap)
        report = layout.check([snap], dict(page_uuid='p', tolerance=tolerance, no_overlap=[rule]))
        self.assertEqual(report['issues'], reference(selected, tolerance, min_gap))

    def test_containment_zero_size_and_exact_gap_boundaries(self):
        rects = [(14, 2, 5, 6), (0, 0, 10, 10), (1, 1, 3, 4), (5, 2, 0, 0),
                 (13.999, 2, 1, 2), (9, 0, 8, 10), (8.999, 0, 8, 10)]
        self.compare_reports(rects, 1, 5)
        self.compare_reports([(y, x, h, w) for x, y, w, h in rects], 1, 5)

    def test_random_layouts_match_all_pairs(self):
        rng = random.Random(7731)
        for _ in range(40):
            rects = [(rng.randrange(80), rng.random() * 80, rng.randrange(25), rng.randrange(25))
                     for _ in range(36)]
            self.compare_reports(rects, rng.random() * 4, rng.random() * 8)

    def test_dense_layout_streams_without_dropping_or_reordering_pairs(self):
        # 单簇可直接识别，两簇则在扫描命中数达到线性上限后切换。
        for spacing in (0, 200):
            rects = [(i % 5 + spacing * (i % 2), i % 3, 100, 100) for i in range(60)]
            with patch.object(layout, '_dense_overlaps', wraps=layout._dense_overlaps) as stream:
                self.compare_reports(rects, 0, 2)
                self.assertEqual(stream.call_count, 2)

    def test_sparse_grid_skips_distant_pairs(self):
        rects = [(x * 20, y * 20, 15, 15) for x in range(10) for y in range(10)]
        with patch.object(layout, '_rects_overlap', wraps=layout._rects_overlap) as compare:
            result = layout.auto_audit([snapshot(rects)], check_overlaps=True)
            self.assertTrue(result['ok'])
            self.assertLess(compare.call_count, 1000)  # 全枚举需要 4950 次。


if __name__ == '__main__':
    unittest.main()
