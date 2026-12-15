"""效率改动的协议、旧宿主兼容、文件失效和编译任务回归。"""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch
import zipfile

import server
from isolated_build_manager import IsolatedBuildManager
from isolated_compiler import IsolatedCompiler
from visible_host import VisibleHost


def rpc(service, *messages, **options):
    init = [{'id': 0, 'method': 'initialize', 'params': {'protocolVersion': '2025-11-25'}},
            {'method': 'notifications/initialized'}]
    wire = '\n'.join(json.dumps(dict(message, jsonrpc='2.0')) for message in [*init, *messages])
    result = io.StringIO()
    with patch('server.sys.stdin', io.StringIO(wire)), patch('server.sys.stdout', result):
        server.serve(service, **options)
    return [json.loads(line) for line in result.getvalue().split('\n') if line]


class ProtocolTests(unittest.TestCase):
    def test_listing_preserves_escaped_ids_and_isolates_profiles(self):
        requests = [{'id': key, 'method': 'tools/list'} for key in ('中"\\\n', 23)]
        for profile, allowed in server.TOOL_PROFILES.items():
            with self.subTest(profile=profile):
                service = Mock()
                init, first, second = rpc(service, *requests, tool_profile=profile)
                self.assertEqual([first['id'], second['id']], ['中"\\\n', 23])
                self.assertEqual(first['result'], second['result'])
                listed = first['result']['tools']
                if allowed is None:
                    self.assertEqual(listed, server.TOOLS)
                else:
                    self.assertEqual({t['name'] for t in listed}, {'fstudio_' + name for name in allowed})
                    self.assertLess(len(json.dumps(listed, ensure_ascii=False).encode()), 24000)
                self.assertIn('fstudio_health' if profile == 'offline' else 'fstudio_session_overview',
                              init['result']['instructions'])
                service.call.assert_not_called()

    def test_omitted_tool_cannot_be_called(self):
        service = Mock()
        _, reply = rpc(service, {'method': 'tools/call', 'id': 1, 'params': {'name': 'fstudio_visible_save'}},
                       tool_profile='offline')
        self.assertEqual(reply['error']['code'], -32602)
        service.call.assert_not_called()

    def test_both_formats_preserve_json_and_errors(self):
        data = {'value': ['温度\\\n"\t', False, None, 1.25, 2**60, '💡']}
        for mode in ('both', 'text'):
            service = Mock()
            service.call.side_effect = [data, RuntimeError('failed'), {'bad': float('nan')}]
            messages = [dict(method='tools/call', id=i, params={'name': 'fstudio_canvas_snapshot'})
                        for i in ('a"\n', 1, 2)]
            _, ok, failure, invalid = rpc(service, *messages, result_format=mode)
            self.assertEqual(ok['id'], 'a"\n')
            self.assertEqual(json.loads(ok['result']['content'][0]['text']), data)
            if mode == 'both':
                self.assertEqual(ok['result']['structuredContent'], data)
            else:
                self.assertNotIn('structuredContent', ok['result'])
            self.assertTrue(failure['result']['isError'])
            self.assertTrue(invalid['result']['isError'])

    def test_numeric_type_guards_and_nested_errors(self):
        for value in (True, '1', None, float('inf'), float('nan')):
            with self.assertRaisesRegex(ValueError, 'arguments.x: expected number'):
                server.validate({'x': value}, server.schema({'x': server.NUM}))
        with self.assertRaisesRegex(ValueError, r'arguments\.reads\[0\].*unknown fields'):
            server.validate({'reads': [{'ref': 'r', 'member': 'a', 'unknown': 1}]},
                            server.BY_NAME['fstudio_model_get_many']['inputSchema'])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = server.FStudio.__new__(server.FStudio)
        self.service.workspace = self.root.resolve()
        self.service.bin = self.root / 'bin'
        self.service.templates = self.root / 'templates'
        self.service._page_ids = {}
        self.service.visible = Mock()
        self.service.visible.request.return_value = dict(pid=42, workspace=str(self.root), features=['session_summary'])
        self.service.builds = Mock()

    def test_overview_same_as_old_host_with_one_read(self):
        host = self.service.visible
        project = str(self.root / 'demo' / 'demo.fsprj')
        pages = [dict(name='主画面', type='Basic', id=1), dict(type='Basic', id=29000)]
        canvas = dict(page={'uuid': 'a'}, total_count=80, duplicate_name_count=2, dirty=True)
        host.read.return_value = dict(project=project, pages=pages, canvas=canvas)
        combined = self.service.session_overview()
        host.read.assert_called_once_with('session_summary')
        self.assertEqual(len(combined['pages_summary']), 1)
        host.read.reset_mock()
        host.request.return_value['features'] = []
        host.read.side_effect = [dict(project=project), dict(pages=pages), canvas]
        legacy = self.service.session_overview()
        self.assertEqual(host.read.call_args_list, [call('state'), call('pages_list'), call('drawing_snapshot', limit=1)])
        for field in ('active_project', 'pages_summary', 'active_canvas'):
            self.assertEqual(combined[field], legacy[field])

    def test_overview_preserves_pending_job_and_partial_results(self):
        host = self.service.visible
        for status in ('running', 'queued'):
            host.read.return_value = dict(status=status, job_id='j')
            result = self.service.session_overview()
            self.assertEqual((result['status'], result['job_id']), (status, 'j'))
        host.read.return_value = dict(project=str(self.root/'demo.fsprj'), pages=[], canvas=None, canvas_error='no view')
        result = self.service.session_overview()
        self.assertEqual(result['pages_summary'], [])
        self.assertEqual(result['canvas_error'], 'no view')
        self.assertIsNone(result['active_canvas'])

    def test_save_uses_acknowledged_project_and_falls_back_only_if_missing(self):
        host = self.service.visible
        self.service.builds.start.return_value = dict(build_id='abc')
        for result in ({'project': 'saved.fsprj'}, {}):
            host.request.return_value = dict(job_id='s', status='completed', result=result)
            host.read.return_value = {'project': 'legacy.fsprj'}
            status = self.service.save_and_build(wait_seconds=0)
            self.assertEqual(status['project'], result.get('project', 'legacy.fsprj'))
            self.assertEqual(host.read.call_count, int(not result))
        self.service.builds.wait_status.assert_not_called()

    def test_cached_template_is_immutable_and_refreshes(self):
        self.service.templates.mkdir()
        path = self.service.templates / 'F010.tpl'
        def write(width):
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('HMI/Frame/Basic/test.wcfg',
                                 f'<r xmlns="{server.NAMESPACE[1:-1]}"><Id>1</Id><Width>{width}</Width><Height>480</Height></r>')
        write(800)
        self.service.list_models()['models'][0]['width'] = -1
        with patch('server.zipfile.ZipFile', side_effect=AssertionError('unnecessary decompression')):
            self.assertEqual(self.service.list_models()['models'][0]['width'], 800)
        write(1024)
        self.assertEqual(self.service.list_models()['models'][0]['width'], 1024)
        path.unlink()
        self.assertEqual(self.service.list_models()['models'], [])

    def test_page_lookup_checks_content_even_with_unchanged_size_and_timestamp(self):
        folder = self.root / 'HMI/Frame/Basic'
        folder.mkdir(parents=True)
        def page(number):
            return f'<r xmlns="{server.NAMESPACE[1:-1]}"><Id>{number}</Id></r>'.encode()
        target, other = folder/'a.wcfg', folder/'b.wcfg'
        target.write_bytes(page(1))
        other.write_bytes(page(2))
        with patch('server.ET.fromstring', wraps=server.ET.fromstring) as parse:
            for _ in range(2):
                self.assertEqual(self.service.find_page(self.root, 1), target.resolve())
            self.assertEqual(parse.call_count, 2)
        original = other.stat()
        other.write_bytes(page(1))
        os.utime(other, ns=(original.st_atime_ns, original.st_mtime_ns))
        with self.assertRaisesRegex(ValueError, 'found 2'):
            self.service.find_page(self.root, 1)
        other.write_bytes(page(29000))
        self.assertEqual(self.service.page_files(self.root), [target.resolve()])
        other.write_bytes(b'<bad')
        with self.assertRaises(server.ET.ParseError):
            self.service.find_page(self.root, 1)


class JobTests(unittest.TestCase):
    def test_compiler_consumes_inline_and_only_polls_original_pending_job(self):
        compiler = IsolatedCompiler.__new__(IsolatedCompiler)
        compiler.pending = {}
        compiler.host = Mock()
        compiler.host.request.side_effect = [
            dict(status='completed', result=1, job_id='i'),
            dict(status='failed', error='denied', job_id='f'),
            dict(status='queued', job_id='j'), dict(status='running', job_id='j'),
            dict(status='completed', result=2, job_id='j')]
        self.assertEqual(compiler.operation('i', 'open_project'), 1)
        with self.assertRaisesRegex(RuntimeError, 'denied'):
            compiler.operation('f', 'build_start')
        self.assertIsNone(compiler.operation('s', 'build_status'))
        self.assertEqual(compiler.operation('s', 'build_status'), 2)
        self.assertEqual(compiler.host.request.call_args_list, [call('open_project'), call('build_start'),
                         call('build_status'), call('job', job_id='j'), call('job', job_id='j')])

    def test_wait_budgets_are_not_shortened(self):
        for owner, method, seconds in [(IsolatedBuildManager, 'wait_status', 60), (VisibleHost, 'wait_job', 30)]:
            obj = owner.__new__(owner)
            obj.request = obj.status = Mock(return_value={'status': 'running'})
            now = [0.0]
            with patch('time.monotonic', side_effect=lambda: now[0]), patch(
                    'time.sleep', side_effect=lambda duration: now.__setitem__(0, now[0] + duration)):
                getattr(obj, method)('id', wait_seconds=seconds)
            self.assertEqual(now[0], seconds)
