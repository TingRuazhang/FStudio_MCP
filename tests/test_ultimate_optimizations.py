import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from canvas_spec import expand_widgets, validate_presets
from server import BY_NAME, FStudio, TOOLS, validate
from visible_host import VisibleHost


VALID_UUID = '11111111-1111-1111-1111-111111111111'


class _FakePipeStream:
    def __init__(self, responses, pre_send_error=None):
        self.responses = list(responses)
        self.pre_send_error = pre_send_error
        self.writes = []
        self.closed = False

    def write(self, data):
        if self.pre_send_error is not None:
            err = self.pre_send_error
            self.pre_send_error = None
            raise err
        self.writes.append(data)
        return len(data)

    def flush(self):
        pass

    def readline(self, _limit=-1):
        if not self.responses:
            return b''
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class VisibleHostPipeKeepAliveTests(unittest.TestCase):
    def _make_host(self, tmp_dir):
        ep = Path(tmp_dir) / 'endpoint.json'
        ep.write_text(json.dumps({'pipe': 'fstudio-mcp-1234', 'pid': 1234}), encoding='utf-8')
        return VisibleHost(ep)

    def test_keepalive_reuses_single_stream_across_requests_and_closes(self):
        with tempfile.TemporaryDirectory(prefix='fstudio-ka-') as tmp:
            host = self._make_host(tmp)
            stream = _FakePipeStream([
                json.dumps({'ok': True, 'data': {'step': 1}}).encode('utf-8') + b'\n',
                json.dumps({'ok': True, 'data': {'step': 2}}).encode('utf-8') + b'\n',
                json.dumps({'ok': True, 'data': {'step': 3}}).encode('utf-8') + b'\n',
            ])
            opens = []

            def fake_open(path):
                opens.append(path)
                return stream

            with patch('visible_host._open_pipe_stream', side_effect=fake_open):
                r1 = host.request('state')
                r2 = host.request('pages_list')
                r3 = host.request('save_project')
                host.close()

            self.assertEqual(len(opens), 1)
            self.assertEqual([r1['step'], r2['step'], r3['step']], [1, 2, 3])
            self.assertEqual(len(stream.writes), 3)
            self.assertTrue(stream.closed)

    def test_readonly_reconnects_once_on_eof_after_reuse(self):
        with tempfile.TemporaryDirectory(prefix='fstudio-ka-') as tmp:
            host = self._make_host(tmp)
            s1 = _FakePipeStream([
                json.dumps({'ok': True, 'data': {'alive': True}}).encode('utf-8') + b'\n',
                # 第二次 read 直接返回 EOF
            ])
            s2 = _FakePipeStream([
                json.dumps({'ok': True, 'data': {'recovered': True}}).encode('utf-8') + b'\n',
            ])
            streams = [s1, s2]

            with patch('visible_host._open_pipe_stream', side_effect=lambda _p: streams.pop(0)):
                try:
                    self.assertTrue(host.request('health')['alive'])
                    self.assertTrue(host.request('state')['recovered'])
                finally:
                    host.close()

            self.assertTrue(s1.closed)
            self.assertTrue(s2.closed)

    def test_non_idempotent_write_does_not_retry_after_send_eof(self):
        with tempfile.TemporaryDirectory(prefix='fstudio-ka-') as tmp:
            host = self._make_host(tmp)
            s1 = _FakePipeStream([
                json.dumps({'ok': True, 'data': {'alive': True}}).encode('utf-8') + b'\n',
                # 第二次写操作发送成功后服务端未返回即关闭，不能重发写入！
            ])
            s2 = _FakePipeStream([
                json.dumps({'ok': True, 'data': {'should_not_run': True}}).encode('utf-8') + b'\n',
            ])
            opens = []

            def fake_open(path):
                opens.append(path)
                return s1 if len(opens) == 1 else s2

            with patch('visible_host._open_pipe_stream', side_effect=fake_open):
                try:
                    host.request('health')
                    with self.assertRaisesRegex(RuntimeError, 'pipe closed'):
                        host.request('save_project')
                finally:
                    host.close()

            self.assertEqual(len(opens), 1)
            self.assertEqual(len(s2.writes), 0)

    def test_presend_oserror_on_reused_stream_reconnects_and_retries(self):
        with tempfile.TemporaryDirectory(prefix='fstudio-ka-') as tmp:
            host = self._make_host(tmp)
            s1 = _FakePipeStream([
                json.dumps({'ok': True, 'data': {'alive': True}}).encode('utf-8') + b'\n',
            ])
            s2 = _FakePipeStream([
                json.dumps({'ok': True, 'data': {'saved': True}}).encode('utf-8') + b'\n',
            ])
            opens = []

            def fake_open(path):
                opens.append(path)
                return s1 if len(opens) == 1 else s2

            with patch('visible_host._open_pipe_stream', side_effect=fake_open):
                try:
                    host.request('health')
                    s1.pre_send_error = BrokenPipeError('stale pipe')
                    res = host.request('save_project')
                    self.assertTrue(res['saved'])
                finally:
                    host.close()

            self.assertEqual(len(opens), 2)


class ToolSchemaCompactnessTests(unittest.TestCase):
    def test_tools_count_methods_and_compact_schema_budget(self):
        self.assertEqual(len(TOOLS), 116)
        self.assertEqual(len(BY_NAME), 116)
        for t in TOOLS:
            self.assertTrue(t['name'] == 'fstudio_health' or hasattr(FStudio, t['name'].removeprefix('fstudio_')), t['name'])
            if 'required' in t['inputSchema']:
                self.assertGreater(len(t['inputSchema']['required']), 0, t['name'])

        total_bytes = len(json.dumps(TOOLS, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        create_many_bytes = len(json.dumps(BY_NAME['fstudio_canvas_create_many']['inputSchema'], ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        self.assertLess(total_bytes, 70000)
        self.assertLess(create_many_bytes, 3000)


class CanvasSpecUltimateTests(unittest.TestCase):
    def test_expand_80_widgets_and_reject_81(self):
        presets = {'btn': {'tool': 'SwitchTool', 'switch_colors': ['#FF1E3A5F', '#FF16A34A']}}
        widgets80 = [
            {
                'name': f'b{i}',
                'preset': 'btn',
                'x': (i % 10) * 70,
                'y': (i // 10) * 50,
                'width': 60,
                'height': 40,
                'bit_switch': {'action': 'Switch', 'address': i},
                'switch_labels': f'K{i}',
            }
            for i in range(80)
        ]
        expanded = expand_widgets(widgets80, presets)
        self.assertEqual(len(expanded), 80)
        self.assertEqual(expanded[0]['tool'], 'Flexem.Studio.GraphicsDesigner.Tools.SwitchTool')

        widgets81 = widgets80 + [dict(widgets80[0], name='b80')]
        with self.assertRaisesRegex(ValueError, '80'):
            expand_widgets(widgets81, presets)

    def test_presets_and_switch_appearance_validation(self):
        with self.assertRaisesRegex(ValueError, 'unknown fields'):
            validate_presets({'bad': {'unknown_field': 1}})
        with self.assertRaisesRegex(ValueError, '30'):
            validate_presets({f'p{i}': {'tool': 'SwitchTool'} for i in range(31)})

        presets = {
            'ind': {
                'tool': 'SwitchTool',
                'tool_properties': {'IsIndicator': True},
                'switch_label_style': {'font_size': 14, 'bold': True, 'color': '#FFFFFFFF'},
                'switch_indicator': {'mode': 'Bit', 'address': 10},
            }
        }
        expanded = expand_widgets([
            {
                'name': 'lamp1',
                'preset': 'ind',
                'x': 10,
                'y': 10,
                'width': 80,
                'height': 40,
                'switch_labels': ['停止', '运行'],
                'switch_label_style': {'color': '#FFFEF08A'},
                'switch_colors': [{'fill': '#FF334155', 'border': '#FF64748B'}, '#FF16A34A'],
                'switch_indicator': {'device_id': VALID_UUID, 'station': 1, 'address': 100, 'bit': 2},
            }
        ], presets)
        self.assertEqual(expanded[0]['switch_label_style']['font_size'], 14)
        self.assertEqual(expanded[0]['switch_label_style']['color'], '#FFFEF08A')
        self.assertEqual(expanded[0]['switch_indicator']['bit'], 2)

        bad_cases = [
            [{'name': 't1', 'tool': 'StaticTextTool', 'text': 'hi', 'x': 0, 'y': 0, 'width': 50, 'height': 20, 'switch_colors': ['#FFFFFFFF']}],
            [{'name': 's1', 'tool': 'SwitchTool', 'x': 0, 'y': 0, 'width': 50, 'height': 20, 'switch_colors': ['#BAD']}],
            [{'name': 's2', 'tool': 'SwitchTool', 'x': 0, 'y': 0, 'width': 50, 'height': 20, 'switch_indicator': {'mode': 'Bad', 'address': 1}}],
            [{'name': 's3', 'tool': 'SwitchTool', 'x': 0, 'y': 0, 'width': 50, 'height': 20, 'switch_indicator': {'mode': 'Bit', 'device_id': VALID_UUID, 'station': 1, 'address': 1}}],
        ]
        for case in bad_cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                expand_widgets(case)


class NewUltimateToolsTests(unittest.TestCase):
    def test_five_new_tools_dispatch_and_schemas(self):
        service = FStudio.__new__(FStudio)
        service.visible = Mock()
        service.visible.request.side_effect = [
            {'ok': True},  # switch_appearance
            {'ok': True},  # page_set_background
            {'ok': True},  # canvas_layout
            {'ok': True},  # canvas_duplicate
            {'job_id': 'j_save', 'status': 'completed', 'result': {'project': 'P:/demo/demo.fsprj'}},  # save_project
        ]
        service.visible.read.return_value = {'project': 'P:/demo/demo.fsprj'}
        service.builds = Mock()
        service.builds.start.return_value = {'build_id': 'b1', 'status': 'running'}
        service.builds.wait_status.return_value = {'build_id': 'b1', 'status': 'succeeded'}

        service.call('fstudio_canvas_configure_switch_appearance', {
            'ref': 'r1',
            'labels': ['关', '开'],
            'label_style': {'font_size': 16, 'color': '#FFFFFFFF', 'bold': True},
            'colors': ['#FF334155', '#FF16A34A'],
            'indicator': {'mode': 'Bit', 'address': 2},
        })
        service.visible.request.assert_any_call(
            'drawing_configure_switch_appearance',
            ref='r1',
            labels=['关', '开'],
            label_style={'font_size': 16, 'color': '#FFFFFFFF', 'bold': True},
            colors=['#FF334155', '#FF16A34A'],
            indicator={'mode': 'Bit', 'address': 2},
        )

        service.call('fstudio_page_set_background', {
            'uuid': VALID_UUID,
            'fill_mode': 'SolidColor',
            'background_color': '#FF0F172A',
        })
        service.visible.request.assert_any_call(
            'page_set_background',
            uuid=VALID_UUID,
            fill_mode='SolidColor',
            background_color='#FF0F172A',
        )

        service.call('fstudio_canvas_layout', {
            'refs': ['a', 'b', 'c'],
            'layout_op': 'distribute_h',
            'gap': 12,
        })
        service.visible.request.assert_any_call(
            'drawing_layout_graphics',
            refs=['a', 'b', 'c'],
            layout_op='distribute_h',
            gap=12,
        )

        service.call('fstudio_canvas_duplicate', {
            'ref': 'a',
            'count': 3,
            'dx': 100,
            'dy': 0,
            'name_prefix': 'btn_',
        })
        service.visible.request.assert_any_call(
            'drawing_duplicate_graphic',
            ref='a',
            count=3,
            dx=100,
            dy=0,
            name_prefix='btn_',
        )

        sb = service.call('fstudio_save_and_build', {'wait_seconds': 25})
        self.assertTrue(sb['saved'])
        self.assertEqual(sb['project'], 'P:/demo/demo.fsprj')
        self.assertEqual(sb['status'], 'succeeded')
        service.builds.wait_status.assert_called_once_with('b1', wait_seconds=25.0)

        validate({'audit': True, 'audit_overlaps': True}, BY_NAME['fstudio_canvas_snapshot']['inputSchema'])
        validate({'name': 'Main', 'background_color': '#FF112233'}, BY_NAME['fstudio_page_create']['inputSchema'])

    def test_drawing_tools_offline_baseline_matches_real_fstudio(self):
        service = FStudio.__new__(FStudio)
        service.visible = Mock()
        service.visible.read.side_effect = RuntimeError('not running')
        tools = service.drawing_tools()
        self.assertEqual(tools['source'], 'offline_baseline')
        names = {t['name'] for t in tools['tools']}
        self.assertIn('SwitchTool', names)
        self.assertIn('AlertAndEventTool', names)
        self.assertNotIn('BitLampTool', names)
        self.assertNotIn('WordLampTool', names)
        self.assertNotIn('AlarmDisplayTool', names)


class HostUltimateContractsTests(unittest.TestCase):
    def test_host_dll_audit_batch80_and_new_features(self):
        dll = Path(__file__).resolve().parents[1] / 'artifacts' / 'FStudioMcp.Visible.dll'
        compiler = Path(r'C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe')
        winbase = Path(r'C:\Windows\Microsoft.NET\Framework\v4.0.30319\WPF\WindowsBase.dll')
        if not compiler.is_file() or not dll.is_file():
            self.skipTest('需要 Windows .NET Framework 4 C# 编译器及已构建插件')
        code = r'''
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;

namespace Flexem.Studio.GraphicsDesigner.Tools {
 public sealed class SwitchTool {}
}

public sealed class ContractPosition {
 public double X {get;set;} public double Y {get;set;} public double Width {get;set;} public double Height {get;set;}
}
public sealed class ContractGraphic {
 public string Comment {get;set;} public Guid UniqueId {get;set;} public ContractPosition Position {get;set;}
}
public sealed class ContractPage {
 public Guid UniqueId {get;set;} public string Name {get;set;} public string Type {get;set;} public int Id {get;set;}
 public int Width {get;set;} public int Height {get;set;} public string ConfigFileName {get;set;}
 public List<ContractGraphic> Graphicses {get;set;}
}
public sealed class ContractView { public bool IsDirty {get;set;} }

public static class UltimateHostCheck {
 static ContractGraphic G(string name, double x, double y, double w, double h) {
  return new ContractGraphic {
   Comment = name,
   UniqueId = Guid.NewGuid(),
   Position = new ContractPosition { X = x, Y = y, Width = w, Height = h }
  };
 }
 public static int Main(string[] args) {
  try {
   return Run(args);
  } catch (Exception ex) {
   while (ex is TargetInvocationException && ex.InnerException != null) ex = ex.InnerException;
   Console.Error.WriteLine(ex.GetType().FullName + ": " + ex.Message + "\n" + ex.StackTrace);
   return 1;
  }
 }
 static int Run(string[] args) {
  var host = Assembly.LoadFrom(Path.GetFullPath(args[0])).GetType("FStudioMcp.VisibleHost", true);
  var flags = BindingFlags.Static | BindingFlags.NonPublic;

  var handle = host.GetMethod("Handle", flags);
  var health = (Dictionary<string, object>)handle.Invoke(null, new object[] { new Dictionary<string, object> { { "op", "health" } } });
  var features = (string[])health["features"];
  if (features.Distinct(StringComparer.Ordinal).Count() != features.Length) throw new InvalidOperationException("Duplicate HostFeatures");
  foreach (string f in new[] {
   "keepalive_pipe", "drawing_configure_switch_appearance", "drawing_layout_graphics",
   "drawing_duplicate_graphic", "drawing_snapshot_audit", "page_set_background",
   "batch_80_widgets", "batch_200_members"
  }) {
   if (!features.Contains(f)) throw new InvalidOperationException("Missing HostFeature: " + f);
  }

  var snapMethod = host.GetMethod("DrawingSnapshot", flags);
  var page = new ContractPage {
   UniqueId = Guid.NewGuid(), Name = "Main", Type = "Basic", Id = 1, Width = 800, Height = 480, ConfigFileName = "main.wcfg",
   Graphicses = new List<ContractGraphic> {
    G("card", 10, 10, 300, 200),
    G("title", 20, 20, 100, 30),       // 完全被 card 包含 -> 不算重叠
    G("partial", 250, 150, 100, 80),   // 与 card 部分重叠 -> overlap_count == 1
    G("oob", 750, 450, 100, 50),       // 越界
    G("", 400, 10, 50, 50),            // 未命名
    G("title", 500, 10, 50, 30),       // 重名
   }
  };
  var view = new ContractView();
  var snap = (Dictionary<string, object>)snapMethod.Invoke(null, new object[] {
   new Dictionary<string, object> { { "audit", true }, { "audit_overlaps", true } },
   view, page
  });
  var audit = (Dictionary<string, object>)snap["audit"];
  if ((bool)audit["ok"]) throw new InvalidOperationException("Audit should fail on issues");
  if ((int)audit["out_of_bounds_count"] != 1) throw new InvalidOperationException("Expected oob=1, got " + audit["out_of_bounds_count"]);
  if ((int)audit["unnamed_count"] != 1) throw new InvalidOperationException("Expected unnamed=1, got " + audit["unnamed_count"]);
  if ((int)audit["duplicate_name_count"] != 1) throw new InvalidOperationException("Expected dup=1, got " + audit["duplicate_name_count"]);
  if ((int)audit["overlap_count"] != 1) throw new InvalidOperationException("Expected overlap=1, got " + audit["overlap_count"]);

  var cleanPage = new ContractPage {
   UniqueId = Guid.NewGuid(), Name = "Clean", Type = "Basic", Id = 2, Width = 800, Height = 480, ConfigFileName = "clean.wcfg",
   Graphicses = new List<ContractGraphic> { G("card", 10, 10, 300, 200), G("title", 20, 20, 100, 30) }
  };
  var cleanSnap = (Dictionary<string, object>)snapMethod.Invoke(null, new object[] {
   new Dictionary<string, object> { { "audit", true }, { "audit_overlaps", true } },
   view, cleanPage
  });
  var cleanAudit = (Dictionary<string, object>)cleanSnap["audit"];
  if (!(bool)cleanAudit["ok"] || (int)cleanAudit["overlap_count"] != 0) throw new InvalidOperationException("Clean page with containment failed audit");

  var validateBatch = host.GetMethod("ValidateBatchSpecifications", flags);
  var widgets80 = new object[80];
  for (int i = 0; i < 80; i++) {
   widgets80[i] = new Dictionary<string, object> {
    { "name", "sw_" + i },
    { "tool", "Flexem.Studio.GraphicsDesigner.Tools.SwitchTool" },
    { "x", 10.0 }, { "y", 10.0 }, { "width", 80.0 }, { "height", 40.0 },
    { "switch_labels", new object[] { "OFF", "ON" } },
    { "switch_label_style", new Dictionary<string, object> { { "font_size", 14 }, { "color", "#FFFFFFFF" }, { "bold", true } } },
    { "switch_colors", new object[] { "#FF334155", new Dictionary<string, object> { { "fill", "#FF16A34A" }, { "border", "#FF86EFAC" } } } },
    { "switch_indicator", new Dictionary<string, object> { { "mode", "Bit" }, { "address", i } } }
   };
  }
  var validated = (System.Collections.IList)validateBatch.Invoke(null, new object[] {
   new Dictionary<string, object> { { "widgets", widgets80 } }, cleanPage
  });
  if (validated.Count != 80) throw new InvalidOperationException("Expected 80 validated widgets");

  var widgets81 = new object[81];
  Array.Copy(widgets80, widgets81, 80);
  var w80 = new Dictionary<string, object>((Dictionary<string, object>)widgets80[0]);
  w80["name"] = "sw_80";
  widgets81[80] = w80;
  bool rejected81 = false;
  try {
   validateBatch.Invoke(null, new object[] { new Dictionary<string, object> { { "widgets", widgets81 } }, cleanPage });
  } catch (TargetInvocationException tie) {
   if (tie.InnerException != null && tie.InnerException.Message.Contains("80")) rejected81 = true;
  }
  if (!rejected81) throw new InvalidOperationException("Expected 81-widget batch rejection");

  Console.WriteLine("PASS ultimate host contracts");
  return 0;
 }
}
'''
        with tempfile.TemporaryDirectory(prefix='fstudio-ult-check-') as tmp:
            src = Path(tmp) / 'Check.cs'
            exe = Path(tmp) / 'Check.exe'
            src.write_text(code, encoding='utf-8')
            build = subprocess.run(
                [str(compiler), '/nologo', '/platform:x86', '/r:System.Core.dll', f'/r:{winbase}', f'/out:{exe}', str(src)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(exe), str(dll)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + build.stderr + run.stderr)
            self.assertIn('PASS ultimate host contracts', run.stdout)


if __name__ == '__main__':
    unittest.main()
