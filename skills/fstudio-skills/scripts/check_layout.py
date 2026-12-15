"""只读检查完整画布快照的几何布局（支持零配置 --auto-audit 和 --plan 精细规则）；不连宿主、不改工程。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import sys


def number(value, minimum=None):
    """接受有限实数并核对可选下界；拒绝布尔值、NaN 和无穷，防止比较静默通过。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Expected a finite number')
    if minimum is not None and value < minimum:
        raise ValueError(f'Expected number >= {minimum}')
    return value


def bounds(value):
    """读取统一矩形；零宽或零高可用于原生直线，不将其误判为非法图元。"""
    return {key: number(value[key], 0 if key in ('width', 'height') else None)
            for key in ('x', 'y', 'width', 'height')}


def unwrap_snapshot(raw):
    """兼容 JSON-RPC 信封、MCP 结构化结果、单条 JSON 文本及已完成的任务结果。"""
    if isinstance(raw, dict) and raw.get('jsonrpc') == '2.0':
        if 'error' in raw:
            raise ValueError('Snapshot RPC failed')
        raw = raw.get('result')
    if isinstance(raw, dict):
        if raw.get('isError'):
            raise ValueError('Snapshot tool failed')
        if 'structuredContent' in raw and isinstance(raw['structuredContent'], dict):
            raw = raw['structuredContent']
        elif 'content' in raw:
            blocks = raw['content']
            if not (isinstance(blocks, list) and len(blocks) == 1 and isinstance(blocks[0], dict)
                    and blocks[0].get('type') == 'text' and isinstance(blocks[0].get('text'), str)):
                raise ValueError('Expected one snapshot JSON text block')
            raw = json.loads(blocks[0]['text'])
        if not isinstance(raw, dict):
            raise ValueError('Expected a snapshot object')
        if 'result' in raw and isinstance(raw['result'], dict) and 'page' in raw['result'] and 'items' in raw['result']:
            if raw.get('status') not in (None, 'completed'):
                raise ValueError(f'Snapshot job is not completed: {raw.get("status")}')
            raw = raw['result']
    return raw


def merge_snapshots(snapshots):
    """合并同页连续的完整分页；缺页、筛选结果、重复身份和混页均作为输入错误拒绝。"""
    if not snapshots:
        raise ValueError('At least one snapshot is required')
    snapshots = [unwrap_snapshot(s) for s in snapshots]
    page = snapshots[0]['page']
    total = snapshots[0]['total_count']
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        raise ValueError('Invalid total_count')
    if not page['uuid']:
        raise ValueError('Missing page UUID')
    number(page['width'], 1); number(page['height'], 1)
    slots = {}
    for snapshot in snapshots:
        if snapshot['page'] != page or snapshot['total_count'] != total:
            raise ValueError('Snapshots belong to different page states')
        if snapshot['scope'] != 'active_page_top_level_only' or snapshot['matched_count'] != total:
            raise ValueError('Provide unfiltered, top-level canvas snapshots')
        offset = snapshot['offset']; items = snapshot['items']
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0 or len(items) > 100:
            raise ValueError('Invalid snapshot pagination')
        expected_next = offset + len(items) if offset + len(items) < total else None
        if snapshot['next_offset'] != expected_next:
            raise ValueError('Inconsistent next_offset')
        for position, item in enumerate(items, offset):
            if position in slots or position >= total or item['index'] != position:
                raise ValueError('Overlapping or inconsistent snapshot pages')
            if not isinstance(item['name'], str) or not item['uuid']:
                raise ValueError('Invalid widget identity')
            bounds(item['bounds'])
            slots[position] = item
    if len(slots) != total:
        raise ValueError('Incomplete snapshots; fetch every next_offset before checking')
    items = [slots[index] for index in sorted(slots)]
    if len({item['uuid'] for item in items}) != len(items):
        raise ValueError('Duplicate widget UUIDs in snapshots')
    return page, items


def _check_out_of_bounds(page, items, tolerance, issues):
    pw, ph = page['width'], page['height']
    for item in items:
        b = item['bounds']
        overflows = []
        if b['x'] < -tolerance:
            overflows.append(f"left({b['x']} < 0)")
        if b['y'] < -tolerance:
            overflows.append(f"top({b['y']} < 0)")
        if b['x'] + b['width'] > pw + tolerance:
            overflows.append(f"right({b['x'] + b['width']} > {pw})")
        if b['y'] + b['height'] > ph + tolerance:
            overflows.append(f"bottom({b['y'] + b['height']} > {ph})")
        if overflows:
            issues.append({'code': 'out_of_bounds', 'name': item['name'], 'bounds': b,
                           'page_size': {'width': pw, 'height': ph}, 'overflows': overflows})


def _rects_overlap(a, b, min_gap, tolerance):
    """当两个矩形水平与垂直方向都小于 min_gap - tolerance 时判定重叠/间距不足。"""
    gap_x = max(b['x'] - (a['x'] + a['width']), a['x'] - (b['x'] + b['width']))
    gap_y = max(b['y'] - (a['y'] + a['height']), a['y'] - (b['y'] + b['height']))
    return gap_x + tolerance < min_gap and gap_y + tolerance < min_gap, gap_x, gap_y


def _dense_overlaps(rects, min_gap, tolerance):
    """密集布局逐对输出，避免为排序再缓存平方级的结果。"""
    for i, a in enumerate(rects):
        for j in range(i + 1, len(rects)):
            overlaps, gx, gy = _rects_overlap(a, rects[j], min_gap, tolerance)
            if overlaps:
                yield i, j, gx, gy


def _overlap_pairs(items, min_gap, tolerance):
    """沿起点取值更多的轴筛选相邻矩形，仍按输入顺序报告所有命中。"""
    rects = [item['bounds'] for item in items]
    n = len(rects)
    axis, size = 'x', 'width'
    if len({r['y'] for r in rects}) > len({r['x'] for r in rects}):
        axis, size = 'y', 'height'
    intervals = sorted((r[axis], i, r[axis] + r[size]) for i, r in enumerate(rects))
    # 所有区间在所选轴上都过近，排序无法跳过任何一对，直接按原顺序遍历。
    if intervals and intervals[-1][0] - min(end for _, _, end in intervals) + tolerance < min_gap:
        return _dense_overlaps(rects, min_gap, tolerance)
    hits = []
    for pos, (_, a, end) in enumerate(intervals):
        for k in range(pos + 1, n):
            start, b, _ = intervals[k]
            # 与 _rects_overlap 保持相同的浮点运算顺序，恰好达到间隙时不报错。
            if start - end + tolerance >= min_gap:
                break
            i, j = (a, b) if a < b else (b, a)
            overlaps, gx, gy = _rects_overlap(rects[i], rects[j], min_gap, tolerance)
            if overlaps:
                hits.append((i, j, gx, gy))
                if len(hits) >= 8 * n:
                    return _dense_overlaps(rects, min_gap, tolerance)
    hits.sort()
    return iter(hits)


def _edge_value(item_bounds, edge):
    if edge == 'left':
        return item_bounds['x']
    if edge == 'right':
        return item_bounds['x'] + item_bounds['width']
    if edge == 'top':
        return item_bounds['y']
    if edge == 'bottom':
        return item_bounds['y'] + item_bounds['height']
    if edge == 'center_x':
        return item_bounds['x'] + item_bounds['width'] / 2.0
    if edge == 'center_y':
        return item_bounds['y'] + item_bounds['height'] / 2.0
    raise ValueError('Unsupported alignment edge: ' + str(edge))


def auto_audit(snapshots, tolerance=1, check_overlaps=False):
    """零配置体检：自动检查越界、未命名、重名，以及可选的成对重叠。"""
    tolerance = number(tolerance, 0)
    page, items = merge_snapshots(snapshots)
    issues = []
    named = defaultdict(list)
    for item in items:
        named[item['name']].append(item)
    for name, matches in named.items():
        if not name or len(matches) > 1:
            issues.append({'code': 'unnamed' if not name else 'duplicate_name', 'name': name, 'count': len(matches)})
    _check_out_of_bounds(page, items, tolerance, issues)
    if check_overlaps:
        for i, j, gx, gy in _overlap_pairs(items, 0, tolerance):
            issues.append({'code': 'overlap', 'name': [items[i]['name'], items[j]['name']],
                           'gap_x': round(gx, 2), 'gap_y': round(gy, 2)})
    counts = dict(Counter(i['code'] for i in issues))
    return {'ok': not issues, 'page_uuid': page['uuid'], 'page_name': page.get('name'),
            'page_size': {'width': page['width'], 'height': page['height']},
            'checked_widgets': len(items), 'issue_counts': counts, 'issues': issues,
            'scope': 'auto_audit_top_level_geometry', 'visual_and_runtime_verified': False}


def check(snapshots, plan):
    """比较稳定名称、类型、尺寸、越界、公共层禁入名单、对齐、间距、不重叠与等尺寸；返回结构化问题列表。"""
    allowed = {'page_uuid', 'tolerance', 'check_bounds', 'expected', 'forbidden_names',
               'align', 'gaps', 'no_overlap', 'same_size'}
    if set(plan) - allowed:
        raise ValueError('Unknown plan fields: ' + ', '.join(sorted(set(plan) - allowed)))
    for field in ('expected', 'forbidden_names', 'align', 'gaps', 'no_overlap', 'same_size'):
        if not isinstance(plan.get(field, []), list):
            raise ValueError(field + ' must be a list')
    if any(not isinstance(name, str) or not name for name in plan.get('forbidden_names', [])):
        raise ValueError('forbidden_names must contain nonempty exact names')
    page, items = merge_snapshots(snapshots)
    if plan['page_uuid'] != page['uuid']:
        raise ValueError('Plan page_uuid does not match snapshots')
    tolerance = number(plan.get('tolerance', 1), 0)
    issues = []; named = defaultdict(list)
    for item in items:
        named[item['name']].append(item)
    expected = plan.get('expected', [])
    if any(count > 1 for count in Counter(item['name'] for item in expected).values()):
        raise ValueError('Duplicate expected widget names')

    def issue(code, name, **details):
        """记录结构化差异；不以固定文案或画布外观推断运行行为。"""
        issues.append(dict(code=code, name=name, **details))

    def unique(name):
        """只返回唯一对象；缺失/重名时记录问题，禁止选择第一个对象继续计算。"""
        matches = named.get(name, [])
        if len(matches) != 1:
            issue('missing' if not matches else 'ambiguous', name, count=len(matches))
            return None
        return matches[0]

    for name, matches in named.items():
        if not name or len(matches) > 1:
            issue('unnamed' if not name else 'duplicate_name', name, count=len(matches))
    if plan.get('check_bounds', False):
        if type(plan['check_bounds']) is not bool:
            raise ValueError('check_bounds must be boolean')
        _check_out_of_bounds(page, items, tolerance, issues)
    for name in plan.get('forbidden_names', []):
        if name in named:
            issue('forbidden_owner', name, count=len(named[name]))
    for wanted in expected:
        if set(wanted) - {'name', 'type', 'bounds'}:
            raise ValueError('Unknown expected-widget fields')
        item = unique(wanted['name'])
        if item is None:
            continue
        if 'type' in wanted and wanted['type'] != item['type']:
            issue('type', item['name'], expected=wanted['type'], actual=item['type'])
        if 'bounds' in wanted:
            for key, value in bounds(wanted['bounds']).items():
                actual = item['bounds'][key]
                if abs(actual - value) > tolerance:
                    issue('bounds', item['name'], member=key, expected=value, actual=actual)
    supported_edges = {'left', 'right', 'top', 'bottom', 'center_x', 'center_y'}
    for rule in plan.get('align', []):
        if set(rule) != {'edge', 'names'} or len(rule['names']) < 2 or len(set(rule['names'])) != len(rule['names']):
            raise ValueError('Alignment requires an edge and at least two distinct names')
        if rule['edge'] not in supported_edges:
            raise ValueError('Unsupported alignment edge')
        selected = [unique(name) for name in rule['names']]
        if any(item is None for item in selected):
            continue
        values = [_edge_value(item['bounds'], rule['edge']) for item in selected]
        if max(values) - min(values) > tolerance:
            issue('alignment', rule['names'], edge=rule['edge'], values=values)
    for rule in plan.get('gaps', []):
        keys = set(rule)
        if not {'axis', 'before', 'after', 'min'} <= keys or keys - {'axis', 'before', 'after', 'min', 'max'} or rule['axis'] not in ('x', 'y') or rule['before'] == rule['after']:
            raise ValueError('Gap requires axis x/y, distinct before/after names, min, and optional max')
        minimum = number(rule['min'], 0)
        maximum = number(rule['max'], minimum) if 'max' in rule else None
        before, after = unique(rule['before']), unique(rule['after'])
        if before is None or after is None:
            continue
        axis = rule['axis']; size = 'width' if axis == 'x' else 'height'
        actual = after['bounds'][axis] - before['bounds'][axis] - before['bounds'][size]
        if actual + tolerance < minimum:
            issue('gap', [rule['before'], rule['after']], axis=axis, minimum=minimum, actual=actual)
        elif maximum is not None and actual - tolerance > maximum:
            issue('gap_max', [rule['before'], rule['after']], axis=axis, maximum=maximum, actual=actual)
    for entry in plan.get('no_overlap', []):
        if isinstance(entry, list):
            group_names, min_gap = entry, 0
        elif isinstance(entry, dict) and set(entry) <= {'names', 'min_gap'} and 'names' in entry:
            group_names = entry['names']
            min_gap = number(entry.get('min_gap', 0), 0)
        else:
            raise ValueError('no_overlap entries must be a list of names or {names, min_gap?}')
        if not isinstance(group_names, list) or len(group_names) < 2 or len(set(group_names)) != len(group_names):
            raise ValueError('no_overlap requires at least two distinct widget names')
        selected = [unique(name) for name in group_names]
        if any(item is None for item in selected):
            continue
        for i, j, gx, gy in _overlap_pairs(selected, min_gap, tolerance):
            issue('overlap', [selected[i]['name'], selected[j]['name']],
                  min_gap=min_gap, gap_x=round(gx, 2), gap_y=round(gy, 2))
    for rule in plan.get('same_size', []):
        if not isinstance(rule, dict) or set(rule) != {'dimension', 'names'} or rule['dimension'] not in ('width', 'height', 'both'):
            raise ValueError('same_size requires dimension (width/height/both) and at least two distinct names')
        if not isinstance(rule['names'], list) or len(rule['names']) < 2 or len(set(rule['names'])) != len(rule['names']):
            raise ValueError('same_size requires at least two distinct widget names')
        selected = [unique(name) for name in rule['names']]
        if any(item is None for item in selected):
            continue
        dims = ('width', 'height') if rule['dimension'] == 'both' else (rule['dimension'],)
        for dim in dims:
            values = [item['bounds'][dim] for item in selected]
            if max(values) - min(values) > tolerance:
                issue('same_size', rule['names'], dimension=dim, values=values)
    counts = dict(Counter(i['code'] for i in issues))
    return {'ok': not issues, 'page_uuid': page['uuid'], 'checked_widgets': len(items),
            'issue_counts': counts, 'issues': issues, 'scope': 'declared_top_level_geometry_only',
            'visual_and_runtime_verified': False}


def main():
    """读取 JSON 并输出结果；退出码 0 为通过、1 为发现问题、2 为输入无效。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', type=Path, action='append', required=True)
    parser.add_argument('--plan', type=Path, help='显式布局规则 JSON（与 --auto-audit 二选一）')
    parser.add_argument('--auto-audit', action='store_true', help='零配置体检：自动检查越界、未命名与重名')
    parser.add_argument('--check-overlaps', action='store_true', help='配合 --auto-audit 额外输出所有重叠控件对')
    parser.add_argument('--tolerance', type=float, default=1.0, help='--auto-audit 容差像素（默认 1）')
    args = parser.parse_args()
    if bool(args.plan) == bool(args.auto_audit):
        print(json.dumps({'ok': False, 'input_error': '请指定 --plan 或 --auto-audit 其中之一'}, ensure_ascii=False))
        return 2
    try:
        snapshots = [json.loads(path.read_text(encoding='utf-8-sig')) for path in args.snapshot]
        if args.auto_audit:
            result = auto_audit(snapshots, tolerance=args.tolerance, check_overlaps=args.check_overlaps)
        else:
            result = check(snapshots, json.loads(args.plan.read_text(encoding='utf-8-sig')))
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({'ok': False, 'input_error': str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
