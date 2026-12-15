"""批量声明的覆盖顺序与对象隔离，不启动 FStudio。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from canvas_spec import expand_widgets


def widget(name, **options):
    return dict(name=name, preset='base', x=0, y=0, width=80, height=40, **options)


class CanvasExpansionTests(unittest.TestCase):
    def test_nested_values_are_independent_across_inputs_and_widgets(self):
        presets = {'base': {
            'tool': 'SwitchTool',
            'switch_colors': [{'fill': '#FF111111'}, {'fill': '#FF222222'}],
            'switch_label_style': {'bold': True, 'font_size': 16},
            'bit_switch': {'action': 'On', 'address': 10},
            'properties': [{'member': 'A', 'value': 1}],
            'local_addresses': [{'member': 'ReadAddress', 'address': 1}],
        }}
        # 同一个覆盖对象也可能由 Python 调用者复用。
        options = dict(switch_labels=['关', '开'], switch_label_style={'font_size': 20},
                       bit_switch={'address': 42}, properties=[{'member': 'B', 'value': 2}])
        widgets = [widget('first', **options), widget('second', **options)]
        before = deepcopy((widgets, presets))
        first, second = expand_widgets(widgets, presets)
        expected = deepcopy(second)
        self.assertEqual(first['switch_label_style'], {'bold': True, 'font_size': 20})
        self.assertEqual(first['bit_switch'], {'action': 'On', 'address': 42})
        self.assertNotIn('preset', first)
        first['switch_colors'][0]['fill'] = '#FFFFFFFF'
        first['switch_labels'][0] = '停'
        first['switch_label_style']['bold'] = False
        first['bit_switch']['address'] = 7
        first['properties'][0]['value'] = 100
        first['properties'][1]['value'] = 200
        first['local_addresses'][0]['address'] = 2
        self.assertEqual(second, expected)
        self.assertEqual((widgets, presets), before)

    def test_path_overrides_keep_order_and_reject_duplicates_on_each_side(self):
        remote = dict(device_id='11111111-2222-3333-4444-555555555555', station=1)
        for field in ('properties', 'local_addresses', 'modbus_rtu_addresses', 'modbus_tcp_addresses'):
            def entry(member, value):
                if field == 'properties':
                    return dict(member=member, value=value)
                return dict(member=member, address=value, **(remote if field.startswith('modbus') else {}))

            base = [entry('A', 1), entry('B', 2)]
            override = [entry('A', 3), entry('C', 4)]
            with self.subTest(field=field):
                presets = {'base': {'tool': 'NumericCharTool', field: base}}
                result = expand_widgets([widget('a', **{field: override})], presets)
                self.assertEqual(result[0][field], [override[0], base[1], override[1]])
                for left, right in ((base + [base[0]], override), (base, override + [override[0]])):
                    with self.assertRaisesRegex(ValueError, f'{field}: duplicate member A'):
                        expand_widgets([widget('a', **{field: right})],
                                       {'base': {'tool': 'NumericCharTool', field: left}})

    def test_property_limit_counts_merged_paths_per_widget(self):
        props = [{'member': f'P{i}', 'value': i} for i in range(60)]
        presets = {'base': {'tool': 'RectangleTool', 'properties': props}}
        widgets = [widget(str(i), properties=[{'member': 'P0', 'value': i}]) for i in range(50)]
        expanded = expand_widgets(widgets, presets)
        self.assertEqual(sum(len(w['properties']) for w in expanded), 3000)
        self.assertEqual(expanded[-1]['properties'][0]['value'], 49)
        with self.assertRaisesRegex(ValueError, '3000'):
            expand_widgets(widgets + [widget('extra')], presets)


if __name__ == '__main__':
    unittest.main()
