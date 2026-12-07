"""批量画布声明的纯数据展开；在连接宿主前拒绝歧义和超限输入。

预设只携带可复用样式及模式。名称和边界仍由每个控件明确提供，
这里不读取原生模型、不缓存对象句柄，也不修改调用者传入的字典。
支持控件短工具名（如 StaticTextTool 自动补全为 Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool）。
"""
from copy import deepcopy
import math
import re

TOOL_NAMESPACE = 'Flexem.Studio.GraphicsDesigner.Tools.'
_SHORT_TOOL_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*Tool$')
_UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def normalize_tool_name(tool):
    """把合法的短工具名（如 StaticTextTool）补全为原生完整命名空间类名。"""
    if isinstance(tool, str) and '.' not in tool and _SHORT_TOOL_RE.fullmatch(tool):
        return TOOL_NAMESPACE + tool
    return tool


def _require_scalar(value, field):
    """新建声明只接受标量，防止导入会话句柄后修改其他控件的共享子模型。"""
    if value is None or type(value) in (bool, str, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    raise ValueError(f'{field}: expected a finite JSON scalar, not a model reference or collection')


def _require_finite(value, field, minimum=None, maximum=None):
    if type(value) is bool or type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f'{field}: expected a finite number')
    if minimum is not None and value < minimum:
        raise ValueError(f'{field}: must be >= {minimum}')
    if maximum is not None and value > maximum:
        raise ValueError(f'{field}: must be <= {maximum}')
    return value


def _require_int(value, field, minimum, maximum):
    if type(value) is not int or not (minimum <= value <= maximum):
        raise ValueError(f'{field}: expected integer in {minimum}..{maximum}')
    return value


def _merge_paths(base, override, field):
    """按属性路径合并，控件覆盖预设；同一声明内部重复路径视为错误。"""
    merged = {}
    for entries in (base, override):
        seen = set()
        for entry in entries:
            path = entry['member']
            if path in seen:
                raise ValueError(f'{field}: duplicate member {path}')
            seen.add(path)
            # 更新已有键不会改变顺序，原生存在先设模式再设参数的依赖。
            merged[path] = deepcopy(entry)
    return list(merged.values())


def expand_widgets(widgets, presets=None):
    """展开已通过 JSON schema 校验的声明，并核对展开后的实际工作量。

    最多 30 个控件、20 个预设、每控件 60 个属性和 8 个本地/RTU 地址，
    全批最多 1200 个属性。引用不存在的预设、重复名称及身份/边界
    属性都在发出任何宿主修改之前失败，避免生成一半才发现声明有误。
    """
    presets = presets or {}
    if not 1 <= len(widgets) <= 30 or len(presets) > 20:
        raise ValueError('Expected 1..30 widgets and at most 20 presets')
    result, names, total = [], set(), 0
    for widget in widgets:
        name = widget['name']
        if not name.strip() or name in names:
            raise ValueError(f'Widget name is blank or duplicated: {name!r}')
        names.add(name)
        preset_name = widget.get('preset')
        if preset_name is not None and preset_name not in presets:
            raise ValueError(f'Unknown preset: {preset_name}')
        base = presets.get(preset_name, {})
        merged = deepcopy(base)
        merged.update(deepcopy({key: value for key, value in widget.items() if key != 'preset'}))
        for field in ('tool_properties', 'text_style', 'numeric_zoom', 'numeric_limits', 'bit_switch', 'switch_action'):
            if field in base or field in widget:
                merged[field] = deepcopy(base.get(field, {}))
                merged[field].update(deepcopy(widget.get(field, {})))
        for field in ('properties', 'local_addresses', 'modbus_rtu_addresses'):
            if field in base or field in widget:
                merged[field] = _merge_paths(base.get(field, []), widget.get(field, []), field)
        if not merged.get('tool'):
            raise ValueError(f'{name}: tool is required on the widget or its preset')
        merged['tool'] = normalize_tool_name(merged['tool'])
        tool_short = merged['tool'].rsplit('.', 1)[-1]
        properties = merged.get('properties', [])
        local_addresses = merged.get('local_addresses', [])
        rtu_addresses = merged.get('modbus_rtu_addresses', [])
        if len(properties) > 60 or len(local_addresses) > 8 or len(rtu_addresses) > 8:
            raise ValueError(f'{name}: expanded property/address limit exceeded')
        overlap = {e['member'] for e in local_addresses} & {e['member'] for e in rtu_addresses}
        if overlap:
            raise ValueError(f'{name}: address member configured in both local_addresses and modbus_rtu_addresses: {sorted(overlap)}')
        for entry in properties:
            # 身份和最终边界由批量操作管理；禁止预设覆盖它们破坏定位或布局。
            if entry['member'].split('.')[0] in ('Position', 'Comment', 'UniqueId', 'Id', 'Name', 'DisplayName', 'GraphicsName'):
                raise ValueError(f'{name}: identity/bounds property is reserved: {entry["member"]}')
            _require_scalar(entry['value'], f'{name}.{entry["member"]}')
        for key, value in merged.get('tool_properties', {}).items():
            _require_scalar(value, f'{name}.tool_properties.{key}')
        for entry in rtu_addresses:
            dev = entry.get('device_id')
            if not isinstance(dev, str) or not _UUID_RE.fullmatch(dev) or dev == '00000000-0000-0000-0000-000000000000':
                raise ValueError(f'{name}.modbus_rtu_addresses.device_id: expected non-empty UUID')
            _require_int(entry.get('station'), f'{name}.modbus_rtu_addresses.station', 1, 247)
            _require_int(entry.get('address'), f'{name}.modbus_rtu_addresses.address', 1, 65536)
            if 'bit' in entry:
                _require_int(entry['bit'], f'{name}.modbus_rtu_addresses.bit', 0, 15)
        if 'numeric_zoom' in merged:
            if tool_short != 'NumericCharTool':
                raise ValueError(f'{name}: numeric_zoom requires NumericCharTool')
            zoom = merged['numeric_zoom']
            _require_finite(zoom.get('gain'), f'{name}.numeric_zoom.gain')
            _require_finite(zoom.get('offset'), f'{name}.numeric_zoom.offset')
            if type(zoom.get('decimal_scaling')) is not bool:
                raise ValueError(f'{name}.numeric_zoom.decimal_scaling: expected boolean')
        if 'numeric_limits' in merged:
            if tool_short != 'NumericCharTool':
                raise ValueError(f'{name}: numeric_limits requires NumericCharTool')
            lim = merged['numeric_limits']
            lo = _require_finite(lim.get('min'), f'{name}.numeric_limits.min', -32768, 65535)
            hi = _require_finite(lim.get('max'), f'{name}.numeric_limits.max', -32768, 65535)
            if lo > hi:
                raise ValueError(f'{name}.numeric_limits: min ({lo}) must not exceed max ({hi})')
            if lim.get('use_limit') is not True:
                raise ValueError(f'{name}.numeric_limits.use_limit: must be true')
        if 'bit_switch' in merged and 'switch_action' in merged:
            raise ValueError(f'{name}: specify either bit_switch or switch_action, not both')
        if 'bit_switch' in merged:
            if tool_short != 'SwitchTool':
                raise ValueError(f'{name}: bit_switch requires SwitchTool')
            sw = merged['bit_switch']
            if sw.get('action') not in ('On', 'Off', 'Switch'):
                raise ValueError(f'{name}.bit_switch.action: expected On, Off or Switch')
            _require_int(sw.get('address'), f'{name}.bit_switch.address', 0, 4294967295)
        if 'switch_action' in merged:
            if tool_short != 'SwitchTool':
                raise ValueError(f'{name}: switch_action requires SwitchTool')
            sw = merged['switch_action']
            if sw.get('action_type') not in ('WindowOper', 'Word', 'DataTransfer', 'RecipeTransfer', 'Print'):
                raise ValueError(f'{name}.switch_action.action_type: unsupported action_type')
        if ('text' in merged or 'text_style' in merged) and merged['tool'] != 'Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool':
            raise ValueError(f'{name}: text/text_style requires StaticTextTool')
        # 原生编译规则要求至少一种语言的标签非空，不能把不完整文字控件当成完成的批量声明。
        if merged['tool'] == 'Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool':
            if not isinstance(merged.get('text'), str) or not merged['text'].strip():
                raise ValueError(f'{name}: StaticTextTool requires nonempty text; use canvas_prepare for staged configuration')
        total += len(properties)
        if total > 1200:
            raise ValueError('Expanded batch exceeds 1200 properties')
        result.append(merged)
    return result
