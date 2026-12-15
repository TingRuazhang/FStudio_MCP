"""扩展功能（切页/字开关、ZOrder、弹窗、串口/TCP、文本库、标签、宏、报警）的离线契约与路由回归测试。"""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from canvas_spec import expand_widgets
from server import API_VERSION, BY_NAME, FStudio, TOOLS, serve, validate


VALID_UUID = '11111111-2222-3333-4444-555555555555'
VALID_UUID_2 = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'


class ExtendedFeaturesTests(unittest.TestCase):
    def switch_widget(self, **changes):
        base = dict(name='btn1', tool='SwitchTool', x=10, y=20, width=120, height=44)
        base.update(changes)
        return base

    def test_expand_window_switch_and_word_switch_and_tcp(self):
        widgets = [
            self.switch_widget(
                name='nav.page2',
                window_switch={'oper_type': 'Switch', 'window_uuid': VALID_UUID, 'trigger': 'KeyUp'},
            ),
            self.switch_widget(
                name='val.inc',
                word_switch={
                    'mode': 'Add', 'address': 101, 'value': 2,
                    'min_value': 0, 'max_value': 100, 'loop': 'ForwardLoop',
                    'device_id': VALID_UUID_2, 'station': 1,
                },
            ),
            dict(
                name='tank.temp', tool='NumericCharTool', x=10, y=80, width=140, height=40,
                modbus_tcp_addresses=[{'member': 'NormalData.ReadAddress', 'device_id': VALID_UUID_2, 'station': 1, 'address': 10}],
            ),
        ]
        expanded = expand_widgets(widgets)
        self.assertEqual(expanded[0]['tool'], 'Flexem.Studio.GraphicsDesigner.Tools.SwitchTool')
        self.assertEqual(expanded[0]['window_switch']['oper_type'], 'Switch')
        self.assertEqual(expanded[1]['word_switch']['loop'], 'ForwardLoop')
        self.assertEqual(expanded[2]['modbus_tcp_addresses'][0]['address'], 10)
        for item in expanded:
            validate(item, BY_NAME['fstudio_canvas_create_many']['inputSchema']['properties']['widgets']['items'])

    def test_switch_mutual_exclusion_and_validation_errors(self):
        bad_cases = [
            # 同一 SwitchTool 不能混配多个动作入口
            [self.switch_widget(bit_switch={'action': 'On', 'address': 1}, window_switch={'oper_type': 'Close'})],
            [self.switch_widget(window_switch={'oper_type': 'Switch'})],  # Switch 缺 window_uuid
            [self.switch_widget(window_switch={'oper_type': 'Popup', 'window_uuid': '00000000-0000-0000-0000-000000000000'})],
            [self.switch_widget(word_switch={'mode': 'Add', 'address': 100, 'value': 1, 'min_value': 50, 'max_value': 10})],
            [self.switch_widget(word_switch={'mode': 'Constant', 'address': 100, 'value': 5, 'device_id': VALID_UUID})],  # 缺 station
            [self.switch_widget(word_switch={'mode': 'Constant', 'address': 70000, 'value': 5, 'device_id': VALID_UUID, 'station': 1})],  # 4X > 65536
            [dict(name='txt1', tool='StaticTextTool', text='hi', x=0, y=0, width=100, height=30, window_switch={'oper_type': 'Close'})],
            [dict(name='num1', tool='NumericCharTool', x=0, y=0, width=100, height=30,
                  local_addresses=[{'member': 'NormalData.ReadAddress', 'address': 10}],
                  modbus_tcp_addresses=[{'member': 'NormalData.ReadAddress', 'device_id': VALID_UUID, 'station': 1, 'address': 10}])],
        ]
        for case in bad_cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                expand_widgets(case)

    def test_all_new_tools_registered_with_expected_annotations(self):
        expected_readonly = {
            'fstudio_port_list': True,
            'fstudio_textlib_list': True,
            'fstudio_label_list': True,
            'fstudio_macro_list': True,
            'fstudio_macro_get': True,
            'fstudio_alarm_list': True,
            'fstudio_canvas_configure_window_switch': False,
            'fstudio_canvas_configure_word_switch': False,
            'fstudio_canvas_reorder': False,
            'fstudio_page_configure_popup': False,
            'fstudio_port_configure_modbus_rtu': False,
            'fstudio_port_add_modbus_tcp': False,
            'fstudio_port_remove_ethernet_plc': False,
            'fstudio_address_configure_modbus_tcp': False,
            'fstudio_textlib_add': False,
            'fstudio_textlib_remove': False,
            'fstudio_label_add': False,
            'fstudio_label_remove': False,
            'fstudio_macro_add': False,
            'fstudio_macro_update': False,
            'fstudio_macro_remove': False,
            'fstudio_alarm_add': False,
            'fstudio_alarm_remove': False,
        }
        self.assertEqual(len(TOOLS), len(BY_NAME))
        for name, ro in expected_readonly.items():
            self.assertIn(name, BY_NAME)
            self.assertEqual(BY_NAME[name]['annotations']['readOnlyHint'], ro)
            self.assertTrue(hasattr(FStudio, name.removeprefix('fstudio_')))

    def test_new_tool_dispatch_and_host_ops(self):
        service = FStudio.__new__(FStudio)
        service.visible = Mock()
        service.visible.read.return_value = {'ok': True}
        service.visible.request.return_value = {'job_id': 'j1', 'status': 'completed'}

        service.call('fstudio_port_list', {})
        service.visible.read.assert_called_with('port_list')
        service.call('fstudio_textlib_list', {})
        service.visible.read.assert_called_with('textlib_list')
        service.call('fstudio_label_list', {})
        service.visible.read.assert_called_with('label_list')
        service.call('fstudio_macro_list', {})
        service.visible.read.assert_called_with('macro_list')
        service.call('fstudio_macro_get', {'id_or_name': 'demo'})
        service.visible.read.assert_called_with('macro_get', id_or_name='demo')
        service.call('fstudio_alarm_list', {'group_id': 1, 'page': 1, 'page_size': 20})
        service.visible.read.assert_called_with('alarm_list', group_id=1, page=1, page_size=20)

        service.call('fstudio_canvas_reorder', {'ref': 'm1', 'action': 'to_top', 'page_uuid': VALID_UUID})
        service.visible.request.assert_called_with('drawing_reorder_graphic', ref='m1', action='to_top', page_uuid=VALID_UUID)
        service.call('fstudio_port_add_modbus_tcp', {'ip': '192.168.1.200', 'port': 502, 'default_station': 1, 'alias': 'TCP1'})
        service.visible.request.assert_called_with('port_add_modbus_tcp', ip='192.168.1.200', port=502, default_station=1, alias='TCP1')
        service.call('fstudio_address_configure_modbus_tcp', {'ref': 'a1', 'device_id': VALID_UUID, 'station': 1, 'address': 100})
        service.visible.request.assert_called_with('drawing_configure_modbus_tcp_address', ref='a1', device_id=VALID_UUID, station=1, address=100)
        service.call('fstudio_page_configure_popup', {'uuid': VALID_UUID, 'is_popup': True, 'popup_position': 'Center'})
        service.visible.request.assert_called_with('page_configure_popup', uuid=VALID_UUID, is_popup=True, popup_position='Center')

    def test_project_devices_extracts_modbus_tcp_details(self):
        xml = """<?xml version="1.0" encoding="utf-8"?>
<HMIProjectInfo xmlns="http://schemas.flexem.com/fs/model/1">
  <DeviceId>287e31a1-f6cc-453b-a27e-b2707ea0f61b</DeviceId>
  <Name>F010</Name>
  <AdjustedColor>16</AdjustedColor>
  <LocalConnectionInfo><Ports /></LocalConnectionInfo>
  <EthernetConnectionInfo>
    <InternetPLCInfos>
      <InternetPLCInfo>
        <DeviceAlias>PLC_TCP_1</DeviceAlias>
        <DeviceId>8a1ddbd0-2743-438b-bee0-c842b848aa63</DeviceId>
        <PLCID>400</PLCID>
        <PLCName>Modbus_TCP</PLCName>
        <DefaultStation>2</DefaultStation>
        <UseAddressStation>false</UseAddressStation>
        <IPAddressInputInfo><Fixed>192.168.1.200</Fixed></IPAddressInputInfo>
        <IPPort><Constant>502</Constant></IPPort>
      </InternetPLCInfo>
    </InternetPLCInfos>
  </EthernetConnectionInfo>
</HMIProjectInfo>"""
        with tempfile.TemporaryDirectory(prefix='fstudio-dev-cfg-') as tmp:
            root = Path(tmp)
            cfg = root / 'HMI' / 'System' / 'ConnectInfo.cfg'
            cfg.parent.mkdir(parents=True, exist_ok=True)
            cfg.write_text(xml, encoding='utf-8')
            service = FStudio.__new__(FStudio)
            info = service._project_devices(root)
        self.assertEqual(len(info['ethernet_plcs']), 1)
        tcp = info['ethernet_plcs'][0]
        self.assertEqual(tcp['ip'], '192.168.1.200')
        self.assertEqual(tcp['port'], '502')
        self.assertEqual(tcp['default_station'], 2)
        self.assertTrue(tcp['modbus_tcp_ready'])

    def test_stdio_tools_list_and_schema_validation(self):
        service = FStudio.__new__(FStudio)
        service.visible = Mock()
        service.visible.read.return_value = {'serial_ports': [], 'ethernet_plcs': []}
        messages = [
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}},
            {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
            {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'fstudio_port_list', 'arguments': {}}},
            {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'fstudio_port_add_modbus_tcp', 'arguments': {'ip': 'not-an-ip'}}},
        ]
        output = io.StringIO()
        with patch('server.sys.stdin', io.StringIO('\n'.join(map(json.dumps, messages)))), patch('server.sys.stdout', output):
            serve(service)
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(replies[0]['result']['serverInfo']['version'], API_VERSION)
        self.assertEqual(len(replies[1]['result']['tools']), 116)
        self.assertFalse(replies[2]['result']['isError'])
        self.assertEqual(replies[3]['error']['code'], -32602)

    def test_host_dll_exposes_new_readonly_and_features(self):
        dll = Path(__file__).resolve().parents[1] / 'artifacts' / 'FStudioMcp.Visible.dll'
        compiler = Path(r'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe')
        if not compiler.is_file() or not dll.is_file():
            self.skipTest('需要 Windows .NET Framework 4 C# 编译器及已构建插件')
        code = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;

public static class ExtendedHostContractCheck {
 public static int Main(string[] args) {
  var host = Assembly.LoadFrom(Path.GetFullPath(args[0])).GetType("FStudioMcp.VisibleHost", true);
  var ro = host.GetMethod("IsReadOnly", BindingFlags.Static | BindingFlags.NonPublic);
  foreach (string op in new[] { "session_summary", "port_list", "textlib_list", "label_list", "macro_list", "macro_get", "alarm_list" }) {
   if (!(bool)ro.Invoke(null, new object[] { op })) throw new InvalidOperationException("Expected read-only: " + op);
  }
  foreach (string op in new[] { "port_add_modbus_tcp", "textlib_add", "label_add", "macro_add", "alarm_add", "page_configure_popup" }) {
   if ((bool)ro.Invoke(null, new object[] { op })) throw new InvalidOperationException("Expected write-protected: " + op);
  }
  var handle = host.GetMethod("Handle", BindingFlags.Static | BindingFlags.NonPublic);
  var health = (Dictionary<string, object>)handle.Invoke(null, new object[] { new Dictionary<string, object> { { "op", "health" } } });
  var features = (string[])health["features"];
  foreach (string f in new[] { "session_summary", "drawing_configure_modbus_tcp_address", "drawing_configure_window_switch", "drawing_configure_word_switch", "drawing_reorder_graphic", "page_configure_popup", "port_management", "textlib_crud", "label_crud", "macro_crud", "alarm_crud" }) {
   if (!features.Contains(f)) throw new InvalidOperationException("Missing host feature: " + f);
  }
  Console.WriteLine("PASS extended host contracts");
  return 0;
 }
}
'''
        with tempfile.TemporaryDirectory(prefix='fstudio-ext-check-') as tmp:
            src = Path(tmp) / 'Check.cs'
            exe = Path(tmp) / 'Check.exe'
            src.write_text(code, encoding='utf-8')
            build = subprocess.run([str(compiler), '/nologo', '/platform:x86', '/r:System.Core.dll', f'/out:{exe}', str(src)],
                                   capture_output=True, text=True, timeout=60)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe), str(dll)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + build.stderr + run.stderr)
            self.assertIn('PASS extended host contracts', run.stdout)


if __name__ == '__main__':
    unittest.main()
