"""同一脚本对比两个源码目录。默认只测内存中的 stdio 协议和批量校验。

--native 另在临时目录内使用已构建的离线桥和本机 F010 模板，不启动编辑器。
"""
import argparse
import io
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest.mock import patch


def measure(action, repeats=9, loops=1):
    action()
    samples = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        for _ in range(loops):
            action()
        samples.append((time.perf_counter_ns() - start) / loops / 1e6)
    return round(statistics.median(samples), 4)


def protocol(server):
    page = {'items': [dict(name=f'温度{i}', uuid=f'item-{i}', index=i, bounds=dict(x=i, y=12, width=80, height=26),
                           model={'$ref': f'handle-{i}'}) for i in range(100)], 'total_count': 100}

    class Fixture:
        def call(self, name, args):
            return page

    def benchmark(method, **options):
        msgs = [dict(jsonrpc='2.0', id=1, method='initialize', params={'protocolVersion': '2025-11-25'}),
                dict(jsonrpc='2.0', method='notifications/initialized')]
        params = dict(name='fstudio_canvas_snapshot') if method == 'tools/call' else {}
        count = 32
        msgs.extend(dict(jsonrpc='2.0', id=i, method=method, params=params) for i in range(2, 2 + count))
        payload = '\n'.join(map(json.dumps, msgs))
        def run():
            output = io.StringIO()
            with patch('sys.stdin', io.StringIO(payload)), patch('sys.stdout', output):
                server.serve(Fixture(), **options)
            return output.getvalue()
        last = run().splitlines()[-1]
        result = json.loads(last)['result']
        stats = dict(bytes=len((last + '\n').encode('utf-8')), ms_per_request=round(measure(run) / count, 4))
        if method == 'tools/list':
            stats['tools'] = len(result['tools'])
        else:
            assert json.loads(result['content'][0]['text']) == page
        return stats

    results = {'list': benchmark('tools/list'), 'snapshot_100': benchmark('tools/call')}
    if hasattr(server, 'TOOL_PROFILES'):
        for profile in ('canvas', 'offline'):
            results['list_' + profile] = benchmark('tools/list', tool_profile=profile)
        results['snapshot_100_text'] = benchmark('tools/call', result_format='text')
    presets = {'default': dict(tool='RectangleTool', properties=[
        {'member': f'Field{i}', 'value': i} for i in range(60)])}
    widgets = [dict(name=f'rect{i}', preset='default', x=i, y=10, width=20, height=20) for i in range(50)]
    args = dict(widgets=widgets, presets=presets)
    def validate_batch():
        server.validate(args, server.BY_NAME['fstudio_canvas_create_many']['inputSchema'])
        for widget in server.expand_widgets(**args):
            server.validate(widget, server.CANVAS_WIDGET)
    results['validate_expand_50x60_ms'] = measure(validate_batch, loops=5)
    return results


def native(server):
    with tempfile.TemporaryDirectory(prefix='fstudio-bench-') as tmp:
        service = server.FStudio(Path(tmp), server.DEFAULT_BIN)
        try:
            results = {'bridge': service.native.call('health')}
            results['list_models_ms'] = measure(service.list_models)
            results['catalog_ms'] = measure(lambda: service.catalog(query='Window', limit=10))
            project = service.create_project('bench', 'F010')['project']
            widgets = [dict(name=f'rect{i}', kind='rectangle', x=(i % 20) * 28, y=(i // 20) * 28,
                            width=25, height=25) for i in range(200)]
            def upsert():
                return service.upsert_widgets(project, 1, widgets)
            created = upsert()
            ids = [(item['id'], item['z_index']) for item in created['widgets']]
            results['replace_200_ms'] = measure(upsert, repeats=7)
            results['list_pages_ms'] = measure(lambda: service.list_pages(project))
            results['list_documents_ms'] = measure(lambda: service.list_documents(project), repeats=5)
            page = service.read_page(project, 1)
            assert [(item['id'], item['z_index']) for item in page['widgets']] == ids
            assert len(ids) >= 200 and len(set(ids)) == len(ids)
            brief = next(p for p in service.list_pages(project)['pages'] if p['id'] == 1)
            assert brief == {key: value for key, value in page.items() if key != 'widgets'}
            assert service.validate_project(project)['valid']
            return results
        finally:
            service.native.close()
            service.visible.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--native', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(args.root.resolve()))
    import server
    print(json.dumps(protocol(server), indent=2), flush=True)
    if args.native:
        print(json.dumps(native(server), indent=2))
