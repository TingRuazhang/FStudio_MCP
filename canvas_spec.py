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
_ARGB_RE = re.compile(r'^#[0-9A-Fa-f]{8}$')
_JSON_SCALARS = frozenset((type(None), bool, int, float, str))
_OBJECT_FIELDS = (
    'tool_properties', 'text_style', 'numeric_zoom', 'numeric_limits',
    'bit_switch', 'switch_action', 'window_switch', 'word_switch',
    'switch_label_style', 'switch_indicator',
)
_PATH_FIELDS = ('properties', 'local_addresses', 'modbus_rtu_addresses', 'modbus_tcp_addresses')
_MERGE_FIELDS = frozenset(_OBJECT_FIELDS + _PATH_FIELDS)
ALLOWED_PRESET_KEYS = frozenset({
    'tool', 'switch_labels', 'switch_colors', 'text', *_MERGE_FIELDS,
})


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


def _require_argb(value, field):
    if not isinstance(value, str) or not _ARGB_RE.fullmatch(value):
        raise ValueError(f'{field}: expected #AARRGGBB hex color')


def validate_presets(presets):
    """校验 presets 字典键名及容器类型，配合精简 schema 保证零漏检。"""
    if not presets:
        return
    if not isinstance(presets, dict) or len(presets) > 30:
        raise ValueError('presets must be an object with at most 30 entries')
    for pname, pval in presets.items():
        if not isinstance(pval, dict):
            raise ValueError(f'presets.{pname}: expected an object')
        unknown = set(pval) - ALLOWED_PRESET_KEYS
        if unknown:
            raise ValueError(f'presets.{pname}: unknown fields {sorted(unknown)}; allowed {sorted(ALLOWED_PRESET_KEYS)}')


def _copy_record(record):
    """常用属性和地址只含不可变标量。遇到嵌套容器时仍隔离整个记录。"""
    for value in record.values():
        if type(value) not in _JSON_SCALARS:
            return deepcopy(record)
    return record.copy()


def _merge_paths(base, override, field):
    """按属性路径合并，控件覆盖预设；同一声明内部重复路径视为错误。"""
    merged = {}
    for entries in (base, override):
        if not isinstance(entries, list):
            raise ValueError(f'{field}: expected an array')
        seen = set()
        for entry in entries:
            if not isinstance(entry, dict) or 'member' not in entry:
                raise ValueError(f'{field}: each entry must be an object with member')
            path = entry['member']
            if path in seen:
                raise ValueError(f'{field}: duplicate member {path}')
            seen.add(path)
            # 更新已有键不会改变顺序，原生存在先设模式再设参数的依赖。
            merged[path] = entry
    return [_copy_record(entry) for entry in merged.values()]


def expand_widgets(widgets, presets=None):
    """展开已通过 JSON schema 校验的声明，并核对展开后的实际工作量。

    最多 80 个控件、30 个预设、每控件 60 个属性和 8 个本地/RTU/TCP 地址，
    全批最多 3000 个属性。引用不存在的预设、重复名称及身份/边界
    属性都在发出任何宿主修改之前失败，避免生成一半才发现声明有误。
    """
    presets = presets or {}
    validate_presets(presets)
    if not 1 <= len(widgets) <= 80 or len(presets) > 30:
        raise ValueError('Expected 1..80 widgets and at most 30 presets')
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
        # 先确定覆盖关系，再复制保留的数据。合并字段在下面各自生成独立副本。
        merged = {**base, **widget}
        merged.pop('preset', None)
        for field, value in merged.items():
            if field not in _MERGE_FIELDS and type(value) not in _JSON_SCALARS:
                merged[field] = deepcopy(value)
        for field in _OBJECT_FIELDS:
            if field in merged:
                bval = base.get(field, {})
                wval = widget.get(field, {})
                if not isinstance(bval, dict) or not isinstance(wval, dict):
                    raise ValueError(f'{name}.{field}: expected an object')
                merged[field] = _copy_record({**bval, **wval})
        for field in _PATH_FIELDS:
            if field in merged:
                merged[field] = _merge_paths(base.get(field, []), widget.get(field, []), field)
        if not merged.get('tool'):
            raise ValueError(f'{name}: tool is required on the widget or its preset')
        merged['tool'] = normalize_tool_name(merged['tool'])
        tool_short = merged['tool'].rsplit('.', 1)[-1]
        properties = merged.get('properties', [])
        local_addresses = merged.get('local_addresses', [])
        rtu_addresses = merged.get('modbus_rtu_addresses', [])
        tcp_addresses = merged.get('modbus_tcp_addresses', [])
        if len(properties) > 60 or len(local_addresses) > 8 or len(rtu_addresses) > 8 or len(tcp_addresses) > 8:
            raise ValueError(f'{name}: expanded property/address limit exceeded')
        local_members = {e['member'] for e in local_addresses}
        rtu_members = {e['member'] for e in rtu_addresses}
        tcp_members = {e['member'] for e in tcp_addresses}
        overlap = (local_members & rtu_members) | (local_members & tcp_members) | (rtu_members & tcp_members)
        if overlap:
            raise ValueError(f'{name}: address member configured in conflicting address lists: {sorted(overlap)}')
        for entry in properties:
            # 身份和最终边界由批量操作管理；禁止预设覆盖它们破坏定位或布局。
            if entry['member'].split('.')[0] in ('Position', 'Comment', 'UniqueId', 'Id', 'Name', 'DisplayName', 'GraphicsName'):
                raise ValueError(f'{name}: identity/bounds property is reserved: {entry["member"]}')
            _require_scalar(entry['value'], f'{name}.{entry["member"]}')
        for key, value in merged.get('tool_properties', {}).items():
            _require_scalar(value, f'{name}.tool_properties.{key}')
        for field_name, addr_entries in (('modbus_rtu_addresses', rtu_addresses), ('modbus_tcp_addresses', tcp_addresses)):
            for entry in addr_entries:
                dev = entry.get('device_id')
                if not isinstance(dev, str) or not _UUID_RE.fullmatch(dev) or dev == '00000000-0000-0000-0000-000000000000':
                    raise ValueError(f'{name}.{field_name}.device_id: expected non-empty UUID')
                _require_int(entry.get('station'), f'{name}.{field_name}.station', 1, 247)
                _require_int(entry.get('address'), f'{name}.{field_name}.address', 1, 65536)
                if 'bit' in entry:
                    _require_int(entry['bit'], f'{name}.{field_name}.bit', 0, 15)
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
        sw_fields = [k for k in ('bit_switch', 'switch_action', 'window_switch', 'word_switch') if k in merged]
        if len(sw_fields) > 1:
            raise ValueError(f'{name}: specify at most one switch configuration, got {sw_fields}')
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
        if 'window_switch' in merged:
            if tool_short != 'SwitchTool':
                raise ValueError(f'{name}: window_switch requires SwitchTool')
            sw = merged['window_switch']
            oper = sw.get('oper_type')
            if oper not in ('Switch', 'Close', 'Popup', 'Return', 'ControlBar', 'BackHome', 'RevokeSwitch'):
                raise ValueError(f'{name}.window_switch.oper_type: unsupported oper_type')
            win_id = sw.get('window_uuid')
            if oper in ('Switch', 'Popup'):
                if not isinstance(win_id, str) or not _UUID_RE.fullmatch(win_id) or win_id == '00000000-0000-0000-0000-000000000000':
                    raise ValueError(f'{name}.window_switch.window_uuid: required non-empty UUID for {oper}')
            elif win_id is not None:
                if not isinstance(win_id, str) or not _UUID_RE.fullmatch(win_id) or win_id == '00000000-0000-0000-0000-000000000000':
                    raise ValueError(f'{name}.window_switch.window_uuid: expected valid UUID')
            if 'trigger' in sw and sw['trigger'] not in ('KeyDown', 'KeyUp'):
                raise ValueError(f'{name}.window_switch.trigger: expected KeyDown or KeyUp')
            if 'auto_popup_password' in sw and type(sw['auto_popup_password']) is not bool:
                raise ValueError(f'{name}.window_switch.auto_popup_password: expected boolean')
        if 'word_switch' in merged:
            if tool_short != 'SwitchTool':
                raise ValueError(f'{name}: word_switch requires SwitchTool')
            sw = merged['word_switch']
            if sw.get('mode') not in ('Constant', 'Add', 'Subtract'):
                raise ValueError(f'{name}.word_switch.mode: expected Constant, Add or Subtract')
            _require_finite(sw.get('value'), f'{name}.word_switch.value', -1e12, 1e12)
            mn = _require_finite(sw['min_value'], f'{name}.word_switch.min_value', -1e12, 1e12) if sw.get('min_value') is not None else None
            mx = _require_finite(sw['max_value'], f'{name}.word_switch.max_value', -1e12, 1e12) if sw.get('max_value') is not None else None
            if mn is not None and mx is not None and mn > mx:
                raise ValueError(f'{name}.word_switch: min_value ({mn}) must not exceed max_value ({mx})')
            if sw.get('loop') is not None and sw['loop'] not in ('None', 'ForwardLoop', 'ReverseLoop'):
                raise ValueError(f'{name}.word_switch.loop: expected None, ForwardLoop or ReverseLoop')
            if sw.get('trigger') is not None and sw['trigger'] not in ('KeyDown', 'KeyUp'):
                raise ValueError(f'{name}.word_switch.trigger: expected KeyDown or KeyUp')
            dev = sw.get('device_id')
            if dev is not None:
                if not isinstance(dev, str) or not _UUID_RE.fullmatch(dev) or dev == '00000000-0000-0000-0000-000000000000':
                    raise ValueError(f'{name}.word_switch.device_id: expected non-empty UUID')
                _require_int(sw.get('station'), f'{name}.word_switch.station', 1, 247)
                _require_int(sw.get('address'), f'{name}.word_switch.address', 1, 65536)
            else:
                _require_int(sw.get('address'), f'{name}.word_switch.address', 0, 4294967295)
        if any(k in merged for k in ('switch_labels', 'switch_label_style', 'switch_colors', 'switch_indicator')):
            if tool_short != 'SwitchTool':
                raise ValueError(f'{name}: switch_labels/colors/indicator require SwitchTool')
        if 'switch_labels' in merged:
            lbls = merged['switch_labels']
            if isinstance(lbls, str):
                if len(lbls) > 512:
                    raise ValueError(f'{name}.switch_labels: max 512 characters')
            elif isinstance(lbls, list) and 1 <= len(lbls) <= 32 and all(isinstance(x, str) and len(x) <= 512 for x in lbls):
                pass
            else:
                raise ValueError(f'{name}.switch_labels: expected string or 1..32 strings')
        if 'switch_label_style' in merged:
            st = merged['switch_label_style']
            if 'font_size' in st:
                _require_finite(st['font_size'], f'{name}.switch_label_style.font_size', 8, 120)
            if 'color' in st:
                _require_argb(st['color'], f'{name}.switch_label_style.color')
            if 'bold' in st and type(st['bold']) is not bool:
                raise ValueError(f'{name}.switch_label_style.bold: expected boolean')
            if 'horizontal_alignment' in st and st['horizontal_alignment'] not in ('Left', 'Center', 'Right'):
                raise ValueError(f'{name}.switch_label_style.horizontal_alignment: expected Left, Center or Right')
            if 'vertical_alignment' in st and st['vertical_alignment'] not in ('Top', 'Center', 'Bottom'):
                raise ValueError(f'{name}.switch_label_style.vertical_alignment: expected Top, Center or Bottom')
        if 'switch_colors' in merged:
            cols = merged['switch_colors']
            if not isinstance(cols, list) or not 1 <= len(cols) <= 32:
                raise ValueError(f'{name}.switch_colors: expected 1..32 entries')
            for c in cols:
                if isinstance(c, str):
                    _require_argb(c, f'{name}.switch_colors')
                elif isinstance(c, dict) and ('fill' in c or 'border' in c):
                    if 'fill' in c and c['fill'] is not None:
                        _require_argb(c['fill'], f'{name}.switch_colors.fill')
                    if 'border' in c and c['border'] is not None:
                        _require_argb(c['border'], f'{name}.switch_colors.border')
                else:
                    raise ValueError(f'{name}.switch_colors: expected #AARRGGBB or {{fill, border}} object')
        if 'switch_indicator' in merged:
            ind = merged['switch_indicator']
            mode = ind.get('mode', 'Bit')
            if mode not in ('Bit', 'Word'):
                raise ValueError(f'{name}.switch_indicator.mode: expected Bit or Word')
            dev = ind.get('device_id')
            if dev is not None:
                if not isinstance(dev, str) or not _UUID_RE.fullmatch(dev) or dev == '00000000-0000-0000-0000-000000000000':
                    raise ValueError(f'{name}.switch_indicator.device_id: expected non-empty UUID')
                _require_int(ind.get('station'), f'{name}.switch_indicator.station', 1, 247)
                _require_int(ind.get('address'), f'{name}.switch_indicator.address', 1, 65536)
                if mode == 'Bit':
                    _require_int(ind.get('bit'), f'{name}.switch_indicator.bit', 0, 15)
            else:
                _require_int(ind.get('address'), f'{name}.switch_indicator.address', 0, 4294967295)
        if ('text' in merged or 'text_style' in merged) and merged['tool'] != 'Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool':
            raise ValueError(f'{name}: text/text_style requires StaticTextTool')
        # 原生编译规则要求至少一种语言的标签非空，不能把不完整文字控件当成完成的批量声明。
        if merged['tool'] == 'Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool':
            if not isinstance(merged.get('text'), str) or not merged['text'].strip():
                raise ValueError(f'{name}: StaticTextTool requires nonempty text; use canvas_prepare for staged configuration')
        total += len(properties)
        if total > 3000:
            raise ValueError('Expanded batch exceeds 3000 properties')
        result.append(merged)
    return result
