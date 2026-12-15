"""验证 MCP 效率优化、扩展批量声明、懒加载桥接、新增工具及升级版 check_layout.py。"""
import copy
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from canvas_spec import expand_widgets, normalize_tool_name
from isolated_build_manager import IsolatedBuildManager
from server import BY_NAME, FStudio, NativeBridge, serve, validate
from visible_host import VisibleHost

_layout_spec = importlib.util.spec_from_file_location('check_layout', ROOT / 'skills/fstudio-skills/scripts/check_layout.py')
check_layout = importlib.util.module_from_spec(_layout_spec)
_layout_spec.loader.exec_module(check_layout)


class CanvasSpecOptimizationTests(unittest.TestCase):
    def test_short_tool_name_normalization(self):
        self.assertEqual(normalize_tool_name('StaticTextTool'), 'Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool')
        self.assertEqual(normalize_tool_name('NumericCharTool'), 'Flexem.Studio.GraphicsDesigner.Tools.NumericCharTool')
        full = 'Flexem.Studio.GraphicsDesigner.Tools.SwitchTool'
        self.assertEqual(normalize_tool_name(full), full)
        self.assertEqual(normalize_tool_name('NotAToolName'), 'NotAToolName')

    def test_extended_batch_presets_and_merge_without_mutating(self):
        dev = '11111111-2222-3333-4444-555555555555'
        presets = {
            'rtu_num': {
                'tool': 'NumericCharTool',
                'tool_properties': {'OperationAttrib': 'NumericDisplay'},
                'properties': [{'member': 'NormalData.IntegerValue', 'value': 4}],
                'numeric_zoom': {'gain': 0.1, 'offset': 0, 'decimal_scaling': False},
                'numeric_limits': {'min': -32768, 'max': 32767, 'use_limit': True},
            },
            'btn': {
                'tool': 'SwitchTool',
                'bit_switch': {'action': 'Switch', 'address': 10},
            },
        }
        widgets = [
            {
                'name': 'temp.val', 'preset': 'rtu_num',
                'x': 100, 'y': 100, 'width': 120, 'height': 40,
                'numeric_zoom': {'offset': -50},
                'modbus_rtu_addresses': [{'member': 'NormalData.ReadAddress', 'device_id': dev, 'station': 2, 'address': 101}],
            },
            {
                'name': 'motor.toggle', 'preset': 'btn',
                'x': 240, 'y': 100, 'width': 100, 'height': 44,
                'bit_switch': {'address': 25},
            },
        ]
        before = copy.deepcopy((widgets, presets))
        expanded = expand_widgets(widgets, presets)
        self.assertEqual((widgets, presets), before)
        self.assertEqual(expanded[0]['tool'], 'Flexem.Studio.GraphicsDesigner.Tools.NumericCharTool')
        self.assertEqual(expanded[0]['numeric_zoom'], {'gain': 0.1, 'offset': -50, 'decimal_scaling': False})
        self.assertEqual(expanded[0]['numeric_limits'], {'min': -32768, 'max': 32767, 'use_limit': True})
        self.assertEqual(expanded[0]['modbus_rtu_addresses'][0]['station'], 2)
        self.assertEqual(expanded[1]['tool'], 'Flexem.Studio.GraphicsDesigner.Tools.SwitchTool')
        self.assertEqual(expanded[1]['bit_switch'], {'action': 'Switch', 'address': 25})

    def test_extended_batch_rejects_invalid_combinations(self):
        dev = '11111111-2222-3333-4444-555555555555'
        bad_cases = [
            # 同一个地址成员同时配本地和 RTU
            [{'name': 'a', 'tool': 'NumericCharTool', 'x': 0, 'y': 0, 'width': 80, 'height': 30,
              'local_addresses': [{'member': 'NormalData.ReadAddress', 'address': 1}],
              'modbus_rtu_addresses': [{'member': 'NormalData.ReadAddress', 'device_id': dev, 'station': 1, 'address': 1}]}],
            # 非 NumericCharTool 配 numeric_zoom
            [{'name': 'a', 'tool': 'RectangleTool', 'x': 0, 'y': 0, 'width': 80, 'height': 30,
              'numeric_zoom': {'gain': 0.1, 'offset': 0, 'decimal_scaling': False}}],
            # numeric_limits min > max 或 use_limit=False
            [{'name': 'a', 'tool': 'NumericCharTool', 'x': 0, 'y': 0, 'width': 80, 'height': 30,
              'numeric_limits': {'min': 100, 'max': 10, 'use_limit': True}}],
            [{'name': 'a', 'tool': 'NumericCharTool', 'x': 0, 'y': 0, 'width': 80, 'height': 30,
              'numeric_limits': {'min': 0, 'max': 100, 'use_limit': False}}],
            # SwitchTool 同时写 bit_switch 和 switch_action
            [{'name': 'a', 'tool': 'SwitchTool', 'x': 0, 'y': 0, 'width': 80, 'height': 30,
              'bit_switch': {'action': 'On', 'address': 1},
              'switch_action': {'action_type': 'WindowOper'}}],
            # 非 SwitchTool 配 bit_switch
            [{'name': 'a', 'tool': 'RectangleTool', 'x': 0, 'y': 0, 'width': 80, 'height': 30,
              'bit_switch': {'action': 'On', 'address': 1}}],
            # RTU station 越界
            [{'name': 'a', 'tool': 'NumericCharTool', 'x': 0, 'y': 0, 'width': 80, 'height': 30,
              'modbus_rtu_addresses': [{'member': 'NormalData.ReadAddress', 'device_id': dev, 'station': 248, 'address': 1}]}],
        ]
        for widgets in bad_cases:
            with self.subTest(widgets=widgets), self.assertRaises(ValueError):
                expand_widgets(widgets)


class ServerOptimizationTests(unittest.TestCase):
    def test_lazy_native_bridge_does_not_spawn_on_init(self):
        bridge = NativeBridge(Path('C:/nonexistent-bin'), lazy=True)
        self.assertIsNone(bridge.proc)
        bridge.close()  # 未启动时 close 应安全无副作用

    def test_annotations_and_actionable_validation_errors(self):
        self.assertTrue(BY_NAME['fstudio_sampling_list']['annotations']['readOnlyHint'])
        self.assertTrue(BY_NAME['fstudio_session_overview']['annotations']['readOnlyHint'])
        self.assertTrue(BY_NAME['fstudio_drawing_tools']['annotations']['readOnlyHint'])
        self.assertFalse(BY_NAME['fstudio_canvas_remove_many']['annotations']['readOnlyHint'])
        self.assertFalse(BY_NAME['fstudio_canvas_remove_many']['annotations']['idempotentHint'])

        with self.assertRaisesRegex(ValueError, "expected one of"):
            validate({'ref': 'r1', 'action': 'Bad', 'address': 1}, BY_NAME['fstudio_canvas_configure_bit_switch']['inputSchema'])
        with self.assertRaisesRegex(ValueError, r'\[0, 30\]'):
            validate({'wait_seconds': 99}, BY_NAME['fstudio_visible_start']['inputSchema'])
        with self.assertRaisesRegex(ValueError, 'allowed'):
            validate({'oops': 1}, BY_NAME['fstudio_visible_start']['inputSchema'])

    def test_canvas_prepare_normalizes_short_tool_name(self):
        service = FStudio.__new__(FStudio)
        service.visible = Mock()
        service.visible.request.return_value = {'job_id': 'j1', 'status': 'completed'}
        service.canvas_prepare(tool='StaticTextTool')
        service.visible.request.assert_called_once_with(
            'drawing_prepare', tool='Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool'
        )

    def test_canvas_remove_many_rejects_duplicates_and_forwards_page_uuid(self):
        service = FStudio.__new__(FStudio)
        service.visible = Mock()
        with self.assertRaises(ValueError):
            service.canvas_remove_many(['r1', 'r1'])
        service.visible.request.assert_not_called()

        uid = '11111111-2222-3333-4444-555555555555'
        service.canvas_remove_many(['r1', 'r2'], page_uuid=uid)
        service.visible.request.assert_called_once_with('drawing_remove_many', refs=['r1', 'r2'], page_uuid=uid)

    def test_sampling_list_uses_readonly_poll(self):
        service = FStudio.__new__(FStudio)
        service.visible = Mock()
        service.visible.read.return_value = {'groups': []}
        self.assertEqual(service.sampling_list(), {'groups': []})
        service.visible.read.assert_called_once_with('page_sampling_list')

    def test_wait_job_and_build_wait_status(self):
        host = VisibleHost('unused')
        host.request = Mock(side_effect=[
            {'job_id': 'j1', 'status': 'running'},
            {'job_id': 'j1', 'status': 'completed', 'result': {'ok': True}},
        ])
        res = host.wait_job('j1', wait_seconds=2)
        self.assertEqual(res['status'], 'completed')
        self.assertEqual(host.request.call_count, 2)

        mgr = IsolatedBuildManager.__new__(IsolatedBuildManager)
        mgr.status = Mock(side_effect=[
            {'build_id': 'a' * 32, 'status': 'running', 'cleanup_complete': False},
            {'build_id': 'a' * 32, 'status': 'completed', 'compiler_success': True, 'cleanup_complete': True},
        ])
        st = mgr.wait_status('a' * 32, wait_seconds=2)
        self.assertTrue(st['compiler_success'])
        self.assertEqual(mgr.status.call_count, 2)

    def test_import_image_repair_origin_waits_for_set_members_before_save(self):
        with tempfile.TemporaryDirectory(prefix='fstudio-img-') as tmp:
            root = Path(tmp)
            proj = root / 'p1/p1.fsprj'
            proj.parent.mkdir(parents=True)
            proj.write_text('x', encoding='utf-8')
            img = root / 'icon.png'
            img.write_bytes(b'\x89PNG\r\n\x1a\n1234')

            service = FStudio.__new__(FStudio)
            service.visible = Mock()
            service.visible.read.side_effect = [
                {'project': str(proj)},
                {'value': {'$ref': 'normal1'}},
                {'value': ''},
            ]
            # set_members 失败时绝不能继续 save_project 或 close_project
            service.visible.request.return_value = {'job_id': 'j_img', 'status': 'failed', 'error': 'write denied'}
            with self.assertRaisesRegex(RuntimeError, 'write denied'):
                service.import_image('pic1', str(img), repair_origin=True)
            ops = [c.args[0] for c in service.visible.request.call_args_list]
            self.assertEqual(ops, ['set_members'])

    def test_session_overview_and_drawing_tools_offline_and_online(self):
        with tempfile.TemporaryDirectory(prefix='fstudio-ov-') as tmp:
            root = Path(tmp)
            ws = root / 'ws'
            pdir = ws / 'demo'
            (pdir / 'HMI/System').mkdir(parents=True)
            (pdir / 'demo.fsprj').write_text('x', encoding='utf-8')
            (pdir / 'HMI/System/ConnectInfo.cfg').write_text(
                '<HMIProjectInfo xmlns="http://schemas.flexem.com/fs/model/1">'
                '<DeviceId>aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa</DeviceId>'
                '<Name>F010</Name><AdjustedColor>16</AdjustedColor>'
                '<LocalConnectionInfo><Ports>'
                '<PortInfo><PortName>COM1</PortName><DeviceId>bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb</DeviceId>'
                '<IsUsed>true</IsUsed><PLCID>4</PLCID><PLCName>Modbus RTU</PLCName><Mode>Master</Mode>'
                '<Baud>19200</Baud><DefaultStation>1</DefaultStation></PortInfo>'
                '</Ports></LocalConnectionInfo></HMIProjectInfo>',
                encoding='utf-8',
            )
            service = FStudio.__new__(FStudio)
            service.workspace = ws.resolve()
            service.bin = root / 'bin'
            service.visible = Mock()
            service.visible.request.side_effect = RuntimeError('Visible FStudio host is not running')
            service.visible.read.side_effect = RuntimeError('Visible FStudio host is not running')

            ov_off = service.session_overview()
            self.assertFalse(ov_off['host_running'])
            self.assertEqual(len(ov_off['workspace_projects']), 1)
            self.assertEqual(ov_off['workspace_projects'][0]['name'], 'demo')

            tools_off = service.drawing_tools(query='Numeric')
            self.assertEqual(tools_off['source'], 'offline_baseline')
            self.assertEqual(tools_off['tools'][0]['name'], 'NumericCharTool')

            # 模拟宿主在线返回完整上下文
            service.visible.request.side_effect = None
            service.visible.request.return_value = {
                'pid': 1234, 'version': '1.1.0-rc', 'workspace': str(ws.resolve()), 'features': ['concurrent_pipe']
            }
            service.visible.read.side_effect = [
                {'project': str(pdir / 'demo.fsprj')},
                {'pages': [{'uuid': 'u1', 'id': 1, 'name': '主画面', 'type': 'Basic', 'width': 800, 'height': 480, 'opened': True, 'dirty': False}]},
                {'page': {'uuid': 'u1', 'name': '主画面', 'width': 800, 'height': 480}, 'total_count': 12, 'duplicate_name_count': 0, 'dirty': False},
            ]
            ov_on = service.session_overview()
            self.assertTrue(ov_on['host_running'])
            self.assertFalse(ov_on['host']['version_match'])  # 旧 RC 宿主仍可分步读取。
            self.assertTrue(ov_on['host']['workspace_match'])
            self.assertEqual(ov_on['active_project']['model'], 'F010')
            self.assertEqual(ov_on['active_project']['color_depth'], 16)
            self.assertTrue(ov_on['active_project']['serial_ports'][0]['modbus_rtu_ready'])
            self.assertEqual(ov_on['active_canvas']['total_widgets'], 12)


class CheckLayoutUpgradeTests(unittest.TestCase):
    def _snap(self, items, width=800, height=480, wrapped=False):
        raw = {
            'page': {'uuid': '11111111-1111-1111-1111-111111111111', 'name': 'P1', 'width': width, 'height': height},
            'scope': 'active_page_top_level_only',
            'total_count': len(items),
            'matched_count': len(items),
            'offset': 0,
            'next_offset': None,
            'items': [
                {'index': i, 'name': it['name'], 'uuid': f'u-{i}', 'type': it.get('type', 'T'), 'bounds': it['bounds']}
                for i, it in enumerate(items)
            ],
        }
        return {'status': 'completed', 'result': raw} if wrapped else raw

    def test_auto_audit_flags_oob_unnamed_duplicates_and_overlaps(self):
        snap = self._snap([
            {'name': 'ok_left', 'bounds': {'x': 10, 'y': 10, 'width': 100, 'height': 40}},
            {'name': 'overlap_right', 'bounds': {'x': 80, 'y': 20, 'width': 100, 'height': 40}},
            {'name': 'oob', 'bounds': {'x': 750, 'y': 10, 'width': 100, 'height': 40}},
            {'name': '', 'bounds': {'x': 10, 'y': 200, 'width': 50, 'height': 20}},
        ], wrapped=True)
        res = check_layout.auto_audit([snap], check_overlaps=True)
        self.assertFalse(res['ok'])
        self.assertEqual(res['issue_counts']['out_of_bounds'], 1)
        self.assertEqual(res['issue_counts']['unnamed'], 1)
        self.assertEqual(res['issue_counts']['overlap'], 1)

    def test_plan_supports_center_align_max_gap_no_overlap_same_size_and_bounds(self):
        snap = self._snap([
            {'name': 'lbl', 'bounds': {'x': 20, 'y': 110, 'width': 100, 'height': 20}},
            {'name': 'val', 'bounds': {'x': 132, 'y': 100, 'width': 100, 'height': 40}},
            {'name': 'unit', 'bounds': {'x': 240, 'y': 110, 'width': 40, 'height': 20}},
        ])
        plan = {
            'page_uuid': '11111111-1111-1111-1111-111111111111',
            'check_bounds': True,
            'align': [{'edge': 'center_y', 'names': ['lbl', 'val', 'unit']}],
            'gaps': [
                {'axis': 'x', 'before': 'lbl', 'after': 'val', 'min': 10, 'max': 15},
                {'axis': 'x', 'before': 'val', 'after': 'unit', 'min': 8, 'max': 12},
            ],
            'no_overlap': [{'names': ['lbl', 'val', 'unit'], 'min_gap': 8}],
            'same_size': [{'dimension': 'width', 'names': ['lbl', 'val']}],
        }
        res = check_layout.check([snap], plan)
        self.assertTrue(res['ok'], res)

        # 触发 gap_max / overlap / same_size 失败
        bad_plan = dict(plan,
                        gaps=[{'axis': 'x', 'before': 'lbl', 'after': 'val', 'min': 4, 'max': 8}],
                        same_size=[{'dimension': 'both', 'names': ['lbl', 'val']}])
        bad_res = check_layout.check([snap], bad_plan)
        self.assertFalse(bad_res['ok'])
        self.assertEqual(bad_res['issue_counts']['gap_max'], 1)
        self.assertEqual(bad_res['issue_counts']['same_size'], 1)


if __name__ == '__main__':
    unittest.main()
