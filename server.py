"""Local stdio MCP adapter for FStudio DTO and in-process model operations. Python 3.11+."""
from __future__ import annotations

import argparse
import base64
from collections import deque
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from visible_host import VisibleHost
from isolated_build_manager import IsolatedBuildManager
from canvas_spec import expand_widgets, normalize_tool_name
from build_snapshot import input_manifest

HERE = Path(__file__).resolve().parent
# MCP 初始化返回的 API 版本与本轮原生宿主保持一致；不据此假定当前进程已经加载匹配 DLL。
API_VERSION = '1.1.0-rc'
NAMESPACE = '{http://schemas.flexem.com/fs/model/1}'
SUPPORTED_PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05')
DEFAULT_BIN = Path(r'C:\Program Files (x86)\Flexem\FStudio 3.x\Bin')


_json = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode


@lru_cache(maxsize=256)
def _template_size(path, mtime_ns, size, ctime_ns):
    """只缓存安装模板的不可变尺寸，文件变动后重新解压。"""
    with zipfile.ZipFile(path, metadata_encoding='gbk') as archive:
        for name in archive.namelist():
            if name.startswith('HMI/Frame/Basic/') and name.endswith('.wcfg'):
                root = ET.fromstring(archive.read(name))
                if root.findtext(NAMESPACE + 'Id') == '1':
                    return int(root.findtext(NAMESPACE + 'Width')), int(root.findtext(NAMESPACE + 'Height'))
    return None


def schema(props=None, required=()):
    spec = {'type': 'object', 'properties': props or {}, 'additionalProperties': False}
    if required:
        spec['required'] = list(required)
    return spec


STR = {'type': 'string', 'minLength': 1, 'maxLength': 512}
NUM = {'type': 'number', 'minimum': 0, 'maximum': 16384}
KEY = {'type': 'string', 'minLength': 1, 'maxLength': 80}
BUILD_ID = {'type': 'string', 'pattern': '^[0-9a-fA-F]{32}$'}
PAGE_UUID = {'type': 'string', 'pattern': '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$'}
PAGE_NAME = {'type': 'string', 'minLength': 1, 'maxLength': 512, 'pattern': r'^(?=.*\S)[^\x00-\x1f\x7f-\x9f]+$'}
PAGE_DIMENSION = {'type': 'integer', 'minimum': 1, 'maximum': 2147483647}
WAIT_SECONDS = {'type': 'number', 'minimum': 0, 'maximum': 30}
DATA_TYPES = ['UInt16', 'Int16', 'UInt32', 'Int32', 'BCD16', 'BCD32', 'Single', 'Double', 'Hex16', 'Hex32', 'Binary16', 'Binary32', 'OCT16', 'OCT32', 'UInt64', 'Int64']
POPUP_FIELDS = {
    'is_popup': {'type': 'boolean'},
    'popup_position': {'type': 'string', 'enum': ['Center', 'Custom']},
    'popup_x': {'type': 'integer', 'minimum': 0, 'maximum': 16384},
    'popup_y': {'type': 'integer', 'minimum': 0, 'maximum': 16384},
    'show_title_bar': {'type': 'boolean'},
    'show_close_button': {'type': 'boolean'},
    'is_monopolistic': {'type': 'boolean'},
}
TRANSMISSION_ARGS = {key: {'type': 'integer', 'minimum': 1 if key in ('count', 'cycle') else 0, 'maximum': 2147483647 if key in ('count', 'cycle') else 4294967295} for key in ('trigger_address', 'source_address', 'target_address', 'count', 'cycle')}
TRANSMISSION_REQUIRED = list(TRANSMISSION_ARGS)
TRANSMISSION_ARGS.update(data_type={'type': 'string', 'enum': ['Word', 'Bit']}, direction={'type': 'string', 'enum': ['OneWay', 'TwoWay']}, conflict_priority={'type': 'string', 'enum': ['SourceAddress', 'TargetAddress']}, direction_control_address={'type': 'integer', 'minimum': 0, 'maximum': 4294967295})
for _notice in ('before_bit', 'after_bit', 'before_word', 'after_word'):
    TRANSMISSION_ARGS[_notice] = schema({'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295}, 'value': {'type': 'boolean'} if _notice.endswith('_bit') else {'type': 'integer', 'minimum': 0, 'maximum': 65535}}, ['address', 'value'])
PROJECT = {'project': STR}
PAGE = dict(PROJECT, page_id={'type': 'integer', 'minimum': 1, 'maximum': 28999})
WIDGET = schema({
    'kind': {'type': 'string', 'enum': ['text', 'rectangle', 'numeric_display']},
    'name': KEY, 'x': NUM, 'y': NUM,
    'width': {'type': 'number', 'minimum': 1, 'maximum': 16384},
    'height': {'type': 'number', 'minimum': 1, 'maximum': 16384},
    'text': {'type': 'string', 'maxLength': 4096},
    'font_size': {'type': 'number', 'minimum': 8, 'maximum': 120},
    'color': {'type': 'string', 'pattern': '^#[0-9A-Fa-f]{8}$'},
    'device_id': {'type': 'string', 'maxLength': 36},
    'register_id': {'type': 'integer', 'enum': [65791, 65540]},
    'address': {'type': 'integer', 'minimum': 0, 'maximum': 799999},
    'station': {'type': 'integer', 'minimum': 1, 'maximum': 247},
    'decimals': {'type': 'integer', 'minimum': 0, 'maximum': 4},
}, ['kind', 'name', 'x', 'y', 'width', 'height'])


def tool(name, description, input_schema, readonly=True):
    return {'name': name, 'description': description, 'inputSchema': input_schema,
            'annotations': {'readOnlyHint': readonly, 'destructiveHint': not readonly,
                            'idempotentHint': readonly or name == 'fstudio_upsert_widgets', 'openWorldHint': False}}


TOOLS = [
    tool('fstudio_session_overview', '一次汇总工作区工程列表、宿主健康/版本/特性、当前打开工程、页面摘要、活动页控件数及本地/Modbus RTU设备信息。开始任务或排查连接时优先调用。', schema()),
    tool('fstudio_drawing_tools', '列出可用的原生绘图工具（支持短名如 StaticTextTool）、公开标量 tool_properties（含枚举值）及当前版本编译验证状态。支持 query 关键字过滤。', schema({'query': {'type': 'string', 'maxLength': 128}})),
    tool('fstudio_trend_bind_sampling', '将未配置的趋势图绑定到已有连续采样组（须先用 address_configure_local 配置 PauseAddress）。创建 0..100 启用曲线并设 Immediate；不覆盖已有曲线。需保存持久化。', schema({'ref':STR,'sample_id':PAGE_UUID},['ref','sample_id']),False),
    tool('fstudio_disk_bind_sampling', '将未配置的圆盘曲线绑定到已有连续采样组（须先配置 NormalInfo.PauseAddress）。不覆盖已有配置；需保存持久化。', schema({'ref':STR,'sample_id':PAGE_UUID},['ref','sample_id']),False),
    tool('fstudio_sampling_add', '创建 1..16 个连续本地 UInt16 通道的周期采样组（不存历史），立即保存配置并返回 sample_id。拒绝重名与地址溢出。', schema({'name': PAGE_NAME, 'address': {'type':'integer','minimum':0,'maximum':4294967295}, 'channels': {'type':'integer','minimum':1,'maximum':16}, 'cycle_ms': {'type':'integer','minimum':1,'maximum':4294967295}}, ['name','address','channels','cycle_ms']), False),
    tool('fstudio_page_transmission_remove', '按当前句柄从活动 Basic 页删除一条数据传输（单撤销事务，保留其余行顺序）。需保存持久化。', schema({'ref': STR}, ['ref']), False),
    tool('fstudio_page_transmission_add', '向活动 Basic 页添加本地 Word/Bit 数据传输（常量长度、本地位 OffToOn 触发、cycle 单位 100ms，关页停止）。TwoWay 支持 conflict_priority 或 direction_control_address（二选一），可选前后位/字通知。需保存持久化。', schema(TRANSMISSION_ARGS, TRANSMISSION_REQUIRED), False),
    tool('fstudio_health', '检查离线 FStudio DLL 桥接进程状态、版本与工作区路径。不启动 FStudio 界面。', schema()),
    tool('fstudio_list_models', '列出本机已安装的 HMI 型号模板及其默认画布宽高。', schema()),
    tool('fstudio_create_project', '离线从型号模板创建新工程（不覆盖已有目录），返回初始页与本地设备 ID。', schema({'name': KEY, 'model': KEY}, ['name', 'model']), False),
    tool('fstudio_list_pages', '通过离线 DLL 反序列化列出工程的业务页面（不含系统页）。', schema(PROJECT, ['project'])),
    tool('fstudio_read_page', '通过离线 DLL 读取指定页面的控件文本、边界与地址。', schema(PAGE, ['project', 'page_id'])),
    tool('fstudio_add_page', '离线新建空白业务页，沿用工程分辨率并分配新 ID/UUID。', schema(dict(PROJECT, name=KEY), ['project', 'name']), False),
    tool('fstudio_upsert_widgets', '离线批量创建或按名替换 text/rectangle/numeric_display 控件（保留稳定 UUID/z-order，带原子备份与回读校验）。', schema(dict(PAGE, widgets={'type': 'array', 'items': WIDGET, 'minItems': 1, 'maxItems': 500}), ['project', 'page_id', 'widgets']), False),
    tool('fstudio_validate_project', '离线反序列化业务页，检查重复 ID/UUID、越界与无效设备引用（结构校验，不替代编译或模拟）。', schema(PROJECT, ['project'])),
]
TOOLS += [
    tool('fstudio_page_timer_remove', '按句柄从活动 Basic 页删除一个定时任务（单撤销事务）。需保存持久化。', schema({'ref':STR},['ref']), False),
    tool('fstudio_catalog', '按类型名关键字检索已安装原生 DTO 与枚举元数据（用于查文件结构，不代表运行已验证）。', schema({'query': {'type':'string'}, 'offset': {'type':'integer','minimum':0}, 'limit': {'type':'integer','minimum':1,'maximum':300}})),
    tool('fstudio_type_schema', '查询原生 DTO 类型的序列化字段名、类型、顺序与枚举值（传入 catalog 返回的完整类型名）。', schema({'type':STR}, ['type'])),
    tool('fstudio_list_documents', '列出工程内 XML/配置文件（含系统页与配置，排除备份）及原生 DTO 反序列化支持状态。', schema(PROJECT,['project'])),
    tool('fstudio_read_document', '读取工程内单个 XML 文档全文、SHA-256 及原生反序列化校验结果。', schema(dict(PROJECT,file=STR),['project','file'])),
    tool('fstudio_patch_document', '按明确叶子路径（支持 1 基兄弟索引如 Graphicses/StaticTextInfo[1]/GraphicsName）原子修改工程 XML，需传当前 expected_sha256，自动备份并做原生序列化回读校验。', schema(dict(PROJECT,file=STR,expected_sha256={'type':'string','pattern':'^[0-9a-f]{64}$'},changes={'type':'array','minItems':1,'maxItems':500,'items':schema({'path':STR,'value':{'type':'string','maxLength':65536}},['path','value'])}),['project','file','expected_sha256','changes']), False),
    tool('fstudio_capabilities', '列出本 MCP 工具覆盖范围、验证基线及 FStudio UI 命令声明清单。', schema()),
    tool('fstudio_clone_widget', '从同工程任意页面（含系统/模板页）克隆单个非组控件到目标页，自动分配新 UUID/名称/编号并备份。', schema(dict(PAGE,source_file=STR,widget_id={'type':'string','pattern':'^[0-9a-fA-F-]{36}$'},name=KEY),['project','page_id','source_file','widget_id','name']), False),
]
TOOLS += [
    tool('fstudio_visible_state', '读取实时 FStudio 宿主、当前工程、HMI 模型与窗口句柄状态。', schema()),
    tool('fstudio_visible_commands', '检索宿主内已加载的原生命令元数据（仅只读发现，不可直接执行）。', schema({'query':{'type':'string'}})),
    tool('fstudio_visible_open_project', '在后台 FStudio 宿主中打开工作区工程。超长路径(>90字符)会提前拒绝。', schema(PROJECT,['project']), False),
    tool('fstudio_visible_run_command', '已禁用的兼容入口，始终返回 BACKGROUND_ONLY；请使用专用画布/模型/编译工具。', schema({'command':STR},['command'])),
    tool('fstudio_visible_save', '后台保存当前打开的工程。', schema(), False),
    tool('fstudio_visible_job', '查询已有后台任务 job_id 的状态/结果/错误。可传 wait_seconds(0..30) 在服务端等待至终态，减少轮询次数。', schema({'job_id':STR,'wait_seconds':WAIT_SECONDS},['job_id'])),
    tool('fstudio_visible_start', '启动带本地宿主插件的 FStudio 或复用已运行实例。建议传 wait_seconds(如 15) 等宿主就绪后一次返回。', schema({'wait_seconds':WAIT_SECONDS}), False),
    tool('fstudio_visible_create_project', '通过原生 HMIProjectCreator 创建新工程并打开（拒绝已有目录及超长路径）。', schema({'name':KEY,'model':KEY},['name','model']), False),
    tool('fstudio_visible_output', '读取 FStudio 原生输出栏分类文本（含编译器消息）。', schema()),
    tool('fstudio_visible_close_project', '关闭当前工程。有未保存修改时默认拒绝，先保存或显式传 discard_unsaved=true 放弃修改。', schema({'discard_unsaved':{'type':'boolean'}}), False),
    tool('fstudio_model_inspect', '检查对象句柄 $ref 的公开属性（含枚举值）及可调用方法签名。重开工程后句柄失效。', schema({'ref':STR},['ref'])),
    tool('fstudio_model_get', '读取单个属性、集合项或集合页（最多 100 项），member 支持 Position.Width 点路径。批量读优先 model_get_many。', schema({'ref':STR,'member':STR,'index':{'type':'integer','minimum':0},'offset':{'type':'integer','minimum':0}},['ref'])),
    tool('fstudio_model_set', '修改单个公开模型属性（支持点路径），value 为标量或兼容 $ref。多项修改优先 model_set_many。需保存持久化。', schema({'ref':STR,'member':STR,'value':{}},['ref','member','value']), False),
    tool('fstudio_model_call', '调用模型公开方法（重载时传 inspect 得到的 signature，拒绝 UI/弹窗方法）。', schema({'ref':STR,'method':STR,'signature':{'type':'string'},'arguments':{'type':'array','items':{},'maxItems':50}},['ref','method']), False),
    tool('fstudio_model_create', '调用原生 Flexem.Studio 类型的静态工厂 CreateAsChild/Create/CreateNew，返回对象句柄。', schema({'type':STR,'method':{'type':'string','enum':['CreateAsChild','Create','CreateNew']},'signature':{'type':'string'},'arguments':{'type':'array','items':{},'maxItems':50}},['type','method']), False),
    tool('fstudio_model_set_many', '一次批量修改同页或同草稿的 1..200 个点路径属性（单原生撤销事务，全量预检，失败回滚）。需保存持久化。', schema({'changes':{'type':'array','minItems':1,'maxItems':200,'items':schema({'ref':STR,'member':STR,'value':{}},['ref','member','value'])}},['changes']), False),
]
TOOLS += [
    tool('fstudio_canvas_prepare', '在后台准备单个控件草稿（不弹窗、不上画布），tool 支持短名如 StaticTextTool。用 model_set 编辑后调 canvas_commit 或 canvas_discard。常见控件优先用 canvas_create_many。', schema({'tool':STR,'tool_properties':{'type':'object','additionalProperties':{}}},['tool']), False),
    tool('fstudio_canvas_commit', '将准备好的 draft_id 按指定坐标尺寸插入当前页（非 upsert）。', schema({'draft_id':STR,'name':KEY,'x':NUM,'y':NUM,'width':{'type':'number','minimum':1,'maximum':16384},'height':{'type':'number','minimum':1,'maximum':16384}},['draft_id','name','x','y','width','height']), False),
    tool('fstudio_canvas_discard', '丢弃未提交的草稿 draft_id（不删除已提交控件）。', schema({'draft_id':STR},['draft_id']), False),
    tool('fstudio_canvas_graphic_remove', '按句柄删除当前页上的单个已提交控件（单撤销事务）。批量删除优先 canvas_remove_many。需保存持久化。', schema({'ref':STR},['ref']), False),
    tool('fstudio_canvas_remove_many', '在一个原生撤销事务中批量删除当前页 1..100 个已提交控件（全量校验归属、失败整体回滚）。可选 page_uuid 防误删。需保存持久化。', schema({'refs':{'type':'array','minItems':1,'maxItems':100,'items':STR},'page_uuid':PAGE_UUID},['refs']), False),
    tool('fstudio_canvas_state', '读取当前活动画布页面、控件集合句柄、脏标记及未提交草稿列表。', schema()),
    tool('fstudio_canvas_show', '在不抢占焦点的情况下显示或恢复最小化的 FStudio 画布窗口。', schema(), False),
    tool('fstudio_address_configure_local', '将直接 AddressInfo/AddressData 绑定到本地设备位/字寄存器（保留数据类型、清理残留字内位标志、单撤销事务）。需保存持久化。', schema({'ref':STR,'address':{'type':'integer','minimum':0,'maximum':4294967295}},['ref','address']), False),
    tool('fstudio_address_configure_modbus_rtu', '将直接地址绑定到本工程已启用的 Modbus RTU 主站端口(PLCID 4)：station 1..247，address 为 4X 1 基地址 1..65536；Bit 地址必传 bit 0..15，Word 不传 bit。需保存持久化。', schema({'ref':STR,'device_id':PAGE_UUID,'station':{'type':'integer','minimum':1,'maximum':247},'address':{'type':'integer','minimum':1,'maximum':65536},'bit':{'type':'integer','minimum':0,'maximum':15}},['ref','device_id','station','address']), False),
    tool('fstudio_numeric_configure_zoom', '以完整原生 DTO 配置 NumericCharInfo 的 Zoom 倍率/偏移（gain/offset 支持正负有限数）及 decimal_scaling 布尔值，并启用两处运算开关。需保存并离线验证缩放效果。', schema({'ref':STR,'gain':{'type':'number'},'offset':{'type':'number'},'decimal_scaling':{'type':'boolean'}},['ref','gain','offset','decimal_scaling']), False),
    tool('fstudio_numeric_configure_limits', '选定 DataType 后，以完整原生 DTO 初始化 NumericCharInfo 上下限常量（use_limit 须为 true 防止 3.0.15685.0 保存丢失子对象），关闭溢出替换与闪烁。需保存持久化。', schema({'ref':STR,'min':{'type':'number','minimum':-32768,'maximum':65535},'max':{'type':'number','minimum':-32768,'maximum':65535},'use_limit':{'type':'boolean','enum':[True]}},['ref','min','max','use_limit']), False),
    tool('fstudio_import_image', '向空 StaticPictureInfo 导入本地 PNG/JPG/GIF/BMP（<=8 MiB），自动复制到 HMI/Lib/ImportImage。设 repair_origin=true 可自动保存、补写 <PictureOrigin>File</PictureOrigin> 并重开工程以通过原生编译。', schema({'ref':STR,'file':STR,'repair_origin':{'type':'boolean','default':False}},['ref','file']), False),
    tool('fstudio_add_language', '添加工程 UI 语言（标准 .NET culture 如 ja-JP，复用首语言字体，拒绝重复）。需保存持久化。', schema({'culture':STR},['culture']), False),
    tool('fstudio_add_user_level', '添加用户权限等级（1..255，可选密码与描述，拒绝重复），立即保存配置。', schema({'level':{'type':'integer','minimum':1,'maximum':255},'password':{'type':'string','maxLength':64},'description':{'type':'string','maxLength':128}},['level']), False),
    tool('fstudio_add_plan_task', '添加计划任务（描述、可选启用/星期/位触发地址），立即保存配置。', schema({'description':STR,'enable':{'type':'boolean'},'days':{'type':'integer','minimum':0,'maximum':255},'start_address':{'type':'integer','minimum':0,'maximum':4294967295},'enable_address':{'type':'integer','minimum':0,'maximum':4294967295}},['description']), False),
    tool('fstudio_add_user_permission', '添加用户账号（名称、可选密码/注销时间/权限），立即保存配置。', schema({'name':STR,'password':{'type':'string','maxLength':64},'logout_time':{'type':'integer','minimum':0,'maximum':65535},'full_permission':{'type':'boolean'},'permission_text':{'type':'string','maxLength':128}},['name']), False),
    tool('fstudio_set_home_window', '按 pages_list 的页面 UUID 设置主页（可选同步设 init_window），立即保存全局配置。', schema({'uuid':PAGE_UUID,'init_window':{'type':'boolean'}},['uuid']), False),
    tool('fstudio_add_plc_control', '添加 PLC 控制命令（拒绝同类重复），立即保存配置。', schema({'control_type':{'type':'string','enum':['SwitchBasicWindow','ReportCurWindowID','BGLightControl','ProcessMacro','SoundControl','PrintScreen','ForceBuzzer','CaptureScreen']},'index':{'type':'integer','minimum':0,'maximum':255},'effective_window':PAGE_UUID,'trigger_address':{'type':'integer','minimum':0,'maximum':4294967295}},['control_type']), False),
    tool('fstudio_add_monitor_register', '添加监控寄存器（别名、可选 id 和本地字地址默认 7100），立即保存配置。', schema({'alias':STR,'id':{'type':'integer','minimum':0,'maximum':2147483647},'address':{'type':'integer','minimum':0,'maximum':4294967295}},['alias']), False),
    tool('fstudio_set_extended_setting', '设置扩展属性（audit_trail/登录记录/jpeg_quality 1..100，至少一项），立即保存配置。', schema({'audit_trail':{'type':'boolean'},'record_login_success':{'type':'boolean'},'record_login_failed':{'type':'boolean'},'jpeg_quality':{'type':'integer','minimum':1,'maximum':100}},[]), False),
    tool('fstudio_set_global_setting', '设置全局配置（网络图标、背光开关/时间/亮度，至少一项），立即保存配置。', schema({'show_network_icon':{'type':'boolean'},'backlit_enabled':{'type':'boolean'},'backlit_time':{'type':'integer','minimum':0,'maximum':65535},'backlit_ratio':{'type':'integer','minimum':0,'maximum':100}},[]), False),
    tool('fstudio_sampling_list', '只读列出工程内所有数据采样组（sample_id、名称、周期 ms）。', schema(), True),
    tool('fstudio_sampling_remove', '按 sample_id 删除采样组并立即保存（请先清理引用它的趋势/圆盘曲线）。', schema({'sample_id':PAGE_UUID},['sample_id']), False),
    tool('fstudio_sampling_update', '按 sample_id 修改采样组名称和/或周期 ms 并立即保存。', schema({'sample_id':PAGE_UUID,'name':PAGE_NAME,'cycle_ms':{'type':'integer','minimum':1,'maximum':4294967295}},['sample_id']), False),
]
TOOLS += [
    tool('fstudio_build_start', '在独立私有桌面进程中隔离编译当前已保存工程快照（先保存再编），返回 build_id；不覆盖编辑器工程。', schema(), False),
    tool('fstudio_build_status', '查询隔离编译 build_id 的状态、compiler_success、错误诊断、产物哈希及 cleanup_complete。建议传 wait_seconds(如 20) 直接等编译结束。', schema({'build_id':BUILD_ID,'wait_seconds':WAIT_SECONDS},['build_id'])),
    tool('fstudio_build_diagnostics', '只读获取当前原生错误报告服务与构建输出快照（不弹窗）。', schema()),
    tool('fstudio_canvas_configure_bit_switch', '为空动作列表 SwitchInfo 初始化 KeyDown 本地位开关动作（On/Off/Switch + 本地位地址，单撤销事务）。需保存持久化。', schema({'ref':STR,'action':{'type':'string','enum':['On','Off','Switch']},'address':{'type':'integer','minimum':0,'maximum':4294967295}},['ref','action','address']), False),
    tool('fstudio_build_cancel', '请求取消隔离编译 build_id，之后继续查 build_status 直到终态且 cleanup_complete=true。', schema({'build_id':BUILD_ID},['build_id']), False),
    tool('fstudio_pages_list', '列出当前工程所有页面（类型、UUID、ID、分辨率、路径、打开与脏状态）。后台修改仅支持非保留 Basic 页。', schema()),
    tool('fstudio_page_create', '后台新建并保存一个 Basic 业务页（不自动打开、不弹窗），可选宽高、弹窗设置及底色 background_color(#AARRGGBB)。', schema(dict({'name':PAGE_NAME,'kind':{'type':'string','enum':['Basic'],'default':'Basic'},'width':PAGE_DIMENSION,'height':PAGE_DIMENSION,'background_color':{'type':'string','pattern':'^#[0-9A-Fa-f]{8}$'}}, **POPUP_FIELDS),['name']), False),
    tool('fstudio_page_open', '按 pages_list 的 UUID 在后台打开或激活非保留 Basic 业务页（不弹属性窗）。', schema({'uuid':PAGE_UUID},['uuid']), False),
    tool('fstudio_page_timer_add', '向活动 Basic 页 TimerList 添加本地位触发定时任务（cycle 单位 100ms，10=1 秒，单撤销事务）。需保存持久化。', schema({'trigger_address':{'type':'integer','minimum':0,'maximum':4294967295},'target_address':{'type':'integer','minimum':0,'maximum':4294967295},'cycle':{'type':'integer','minimum':1,'maximum':2147483647},'action':{'type':'string','enum':['SetON','SetOFF','CycleSwitch']}},['trigger_address','target_address','cycle','action']), False),
    tool('fstudio_page_rename', '按 UUID 重命名非保留 Basic 页（已打开页走撤销事务需保存；未打开页自动备份并立即保存）。', schema({'uuid':PAGE_UUID,'name':PAGE_NAME},['uuid','name']), False),
    tool('fstudio_page_copy', '深拷贝同工程非保留 Basic 页并刷新页面与内部控件 UUID（保留外部资源与地址引用，不自动打开）。', schema({'uuid':PAGE_UUID,'name':PAGE_NAME},['uuid','name']), False),
    tool('fstudio_page_delete', '无弹窗删除非保留 Basic 页并自动备份（保护最后 Basic 页、主页、屏保与系统保留页）。', schema({'uuid':PAGE_UUID},['uuid']), False),
]
# 新工具保留原来的逐控件入口，调用方可以按当前宿主能力选择通路。
# 点路径是公开属性名组成的路径，不接受索引表达式或任意代码。
MEMBER_PATH = {'type': 'string', 'minLength': 1, 'maxLength': 512,
               'pattern': r'^[A-Za-z_][A-Za-z_0-9]*(\.[A-Za-z_][A-Za-z_0-9]*){0,15}$'}
PROPERTY_VALUE = schema({'member': MEMBER_PATH, 'value': {}}, ['member', 'value'])
MODEL_READ = schema({'ref': STR, 'member': MEMBER_PATH,
                     'index': {'type': 'integer', 'minimum': 0},
                     'offset': {'type': 'integer', 'minimum': 0}}, ['ref'])
CANVAS_STYLE = schema({'font_size': {'type': 'number', 'minimum': 8, 'maximum': 120},
                       'color': {'type': 'string', 'pattern': '^#[0-9A-Fa-f]{8}$'},
                       'bold': {'type': 'boolean'}, 'font_name': STR})
MODBUS_RTU_ENTRY = schema({
    'member': MEMBER_PATH, 'device_id': PAGE_UUID,
    'station': {'type': 'integer', 'minimum': 1, 'maximum': 247},
    'address': {'type': 'integer', 'minimum': 1, 'maximum': 65536},
    'bit': {'type': 'integer', 'minimum': 0, 'maximum': 15},
}, ['member', 'device_id', 'station', 'address'])
NUMERIC_ZOOM_SPEC = schema({
    'gain': {'type': 'number'}, 'offset': {'type': 'number'},
    'decimal_scaling': {'type': 'boolean'},
}, ['gain', 'offset', 'decimal_scaling'])
NUMERIC_LIMITS_SPEC = schema({
    'min': {'type': 'number', 'minimum': -32768, 'maximum': 65535},
    'max': {'type': 'number', 'minimum': -32768, 'maximum': 65535},
    'use_limit': {'type': 'boolean', 'enum': [True]},
}, ['min', 'max', 'use_limit'])
BIT_SWITCH_SPEC = schema({
    'action': {'type': 'string', 'enum': ['On', 'Off', 'Switch']},
    'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295},
}, ['action', 'address'])
SWITCH_ACTION_SPEC = schema({
    'action_type': {'type': 'string', 'enum': ['WindowOper', 'Word', 'DataTransfer', 'RecipeTransfer', 'Print']},
    'source_address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295},
    'target_address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295},
}, ['action_type'])
WINDOW_SWITCH_SPEC = schema({
    'oper_type': {'type': 'string', 'enum': ['Switch', 'Close', 'Popup', 'Return', 'ControlBar', 'BackHome', 'RevokeSwitch']},
    'window_uuid': PAGE_UUID,
    'trigger': {'type': 'string', 'enum': ['KeyDown', 'KeyUp']},
    'auto_popup_password': {'type': 'boolean'},
}, ['oper_type'])
WORD_SWITCH_SPEC = schema({
    'mode': {'type': 'string', 'enum': ['Constant', 'Add', 'Subtract']},
    'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295},
    'value': {'type': 'number'},
    'min_value': {'type': 'number'},
    'max_value': {'type': 'number'},
    'loop': {'type': 'string', 'enum': ['None', 'ForwardLoop', 'ReverseLoop']},
    'data_type': {'type': 'string', 'enum': DATA_TYPES},
    'device_id': PAGE_UUID,
    'station': {'type': 'integer', 'minimum': 1, 'maximum': 247},
    'trigger': {'type': 'string', 'enum': ['KeyDown', 'KeyUp']},
}, ['mode', 'address', 'value'])
ARGB_COLOR = {'type': 'string', 'pattern': '^#[0-9A-Fa-f]{8}$'}
SWITCH_LABEL_STYLE = schema({
    'font_size': {'type': 'number', 'minimum': 8, 'maximum': 120},
    'color': ARGB_COLOR,
    'bold': {'type': 'boolean'},
    'font_name': STR,
    'horizontal_alignment': {'type': 'string', 'enum': ['Left', 'Center', 'Right']},
    'vertical_alignment': {'type': 'string', 'enum': ['Top', 'Center', 'Bottom']},
})
SWITCH_INDICATOR_SPEC = schema({
    'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295},
    'mode': {'type': 'string', 'enum': ['Bit', 'Word']},
    'device_id': PAGE_UUID,
    'station': {'type': 'integer', 'minimum': 1, 'maximum': 247},
    'bit': {'type': 'integer', 'minimum': 0, 'maximum': 15},
    'data_type': {'type': 'string', 'enum': DATA_TYPES},
    'negative_logic': {'type': 'boolean'},
}, ['address'])
CANVAS_PRESET_FIELDS = {
    'tool': STR,
    'tool_properties': {'type': 'object', 'maxProperties': 20, 'additionalProperties': {}},
    'properties': {'type': 'array', 'maxItems': 60, 'items': PROPERTY_VALUE},
    'local_addresses': {'type': 'array', 'maxItems': 8, 'items': schema({
        'member': MEMBER_PATH, 'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295}
    }, ['member', 'address'])},
    'modbus_rtu_addresses': {'type': 'array', 'maxItems': 8, 'items': MODBUS_RTU_ENTRY},
    'modbus_tcp_addresses': {'type': 'array', 'maxItems': 8, 'items': MODBUS_RTU_ENTRY},
    'numeric_zoom': NUMERIC_ZOOM_SPEC,
    'numeric_limits': NUMERIC_LIMITS_SPEC,
    'bit_switch': BIT_SWITCH_SPEC,
    'switch_action': SWITCH_ACTION_SPEC,
    'window_switch': WINDOW_SWITCH_SPEC,
    'word_switch': WORD_SWITCH_SPEC,
    'switch_labels': {},
    'switch_label_style': SWITCH_LABEL_STYLE,
    'switch_colors': {'type': 'array', 'minItems': 1, 'maxItems': 32, 'items': {}},
    'switch_indicator': SWITCH_INDICATOR_SPEC,
    'text': {'type': 'string', 'maxLength': 4096}, 'text_style': CANVAS_STYLE,
}
CANVAS_WIDGET = schema(dict(CANVAS_PRESET_FIELDS, name=KEY, preset=KEY, x=NUM, y=NUM,
    width={'type': 'number', 'minimum': 1, 'maximum': 16384},
    height={'type': 'number', 'minimum': 1, 'maximum': 16384}), ['name', 'x', 'y', 'width', 'height'])
_TOOL_WIDGET_SUMMARY = schema({
    'name': KEY, 'preset': KEY, 'tool': STR,
    'x': NUM, 'y': NUM, 'width': {'type': 'number', 'minimum': 1, 'maximum': 16384},
    'height': {'type': 'number', 'minimum': 1, 'maximum': 16384},
    'tool_properties': {'type': 'object', 'maxProperties': 20},
    'properties': {'type': 'array', 'maxItems': 60},
    'local_addresses': {'type': 'array', 'maxItems': 8},
    'modbus_rtu_addresses': {'type': 'array', 'maxItems': 8},
    'modbus_tcp_addresses': {'type': 'array', 'maxItems': 8},
    'numeric_zoom': {'type': 'object'}, 'numeric_limits': {'type': 'object'},
    'bit_switch': {'type': 'object'}, 'switch_action': {'type': 'object'},
    'window_switch': {'type': 'object'}, 'word_switch': {'type': 'object'},
    'switch_labels': {}, 'switch_label_style': {'type': 'object'},
    'switch_colors': {'type': 'array', 'maxItems': 32}, 'switch_indicator': {'type': 'object'},
    'text': {'type': 'string', 'maxLength': 4096}, 'text_style': {'type': 'object'},
}, ['name', 'x', 'y', 'width', 'height'])
TOOLS += [
    tool('fstudio_model_get_many', '一次批量读取 1..200 个点路径属性或显式集合页（集合默认仅返句柄，传 index/offset 才展开）。',
         schema({'reads': {'type': 'array', 'minItems': 1, 'maxItems': 200, 'items': MODEL_READ}}, ['reads'])),
    tool('fstudio_model_apply_many', '把同一组点路径属性应用到同页或同草稿多个句柄（展开<=200 项，单撤销事务，失败回滚）。需保存持久化。',
         schema({'refs': {'type': 'array', 'minItems': 1, 'maxItems': 200, 'items': STR},
                 'properties': {'type': 'array', 'minItems': 1, 'maxItems': 200, 'items': PROPERTY_VALUE}}, ['refs', 'properties']), False),
    tool('fstudio_canvas_snapshot', '紧凑回读当前页顶层控件（含坐标、z_index），支持 page_uuid、names/name_prefix/types 筛选、members 顺带读值及 audit/audit_overlaps 内联布局体检。',
         schema({'page_uuid': PAGE_UUID, 'names': {'type': 'array', 'minItems': 1, 'maxItems': 100, 'items': STR},
                 'name_prefix': STR, 'types': {'type': 'array', 'minItems': 1, 'maxItems': 20, 'items': STR},
                 'members': {'type': 'array', 'minItems': 1, 'maxItems': 10, 'items': MEMBER_PATH},
                 'audit': {'type': 'boolean'}, 'audit_overlaps': {'type': 'boolean'},
                 'offset': {'type': 'integer', 'minimum': 0}, 'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100}})),
    tool('fstudio_canvas_create_many', '在当前 Basic 页一次创建 1..80 个控件（单撤销组）。支持短名、presets，并可一步配完地址、倍率/限值、bit/window/word_switch、switch_labels/colors/indicator 及 text/text_style。拒绝重名，检查 bounds_adjusted 后保存。',
         schema({'page_uuid': PAGE_UUID, 'widgets': {'type': 'array', 'minItems': 1, 'maxItems': 80, 'items': _TOOL_WIDGET_SUMMARY},
                 'presets': {'type': 'object', 'maxProperties': 30, 'additionalProperties': {'type': 'object'}}}, ['widgets']), False),
]
BY_NAME = {t['name']: t for t in TOOLS}

# 将宿主已有的原生开关动作初始化器暴露为标准 MCP 工具，不依赖具体工程的页面结构。
# 仅配置草稿/画布中的原生开关，不执行动作，不读写硬件；宿主仍拒绝非空动作列表。
_switch_action_tool = tool('fstudio_canvas_configure_switch_action',
    '为空动作列表 SwitchInfo 初始化一个原生动作（WindowOper/Word/DataTransfer/RecipeTransfer/Print），返回带作用域的动作句柄。需保存持久化。',
    schema({'ref': STR, 'action_type': {'type':'string','enum':['WindowOper','Word','DataTransfer','RecipeTransfer','Print']}}, ['ref','action_type']), False)
TOOLS.append(_switch_action_tool)
BY_NAME[_switch_action_tool['name']] = _switch_action_tool
_public_open_tool=tool('fstudio_public_page_open','打开当前工程的原生公共页（PublicWindow），不修改页面编号与类型、不弹设置窗。',schema(),False)
TOOLS.append(_public_open_tool)
BY_NAME[_public_open_tool['name']]=_public_open_tool
for _preview_tool in [
    tool('fstudio_canvas_render','将当前编辑器画布渲染导出为工作区 PNG（编辑态截图，不替代模拟器验收）。',schema({'file':STR},['file'])),
    tool('fstudio_simulate_offline','保存工程并调用厂商原生离线模拟入口（IsOnLine=false）。',schema(),False),
    tool('fstudio_simulate_compiled','核对成功编译 build_id 的源码清单与产物哈希后写入本工程 Bin 并启动官方离线预览（SimPlc），保留 temp 记录且不重复编译。',schema({'build_id':BUILD_ID},['build_id']),False),
    tool('fstudio_simulator_helper_close','在模拟窗口退出后，正常关闭本宿主创建的 FCS 隐藏辅助进程（不强制终止）。',schema(),False),
    tool('fstudio_simulator_capture','截取当前宿主启动的离线模拟器窗口客户区并保存为工作区 PNG。',schema({'file':STR},['file'])),
    tool('fstudio_simulator_close','向本宿主启动的离线模拟器窗口请求正常关闭（核实归属，不强制终止）。',schema(),False),
    tool('fstudio_simulator_close_project_preview','正常关闭当前宿主启动的本工程离线预览窗口（匹配路径、父 PID、fshmi.bin 与 SimPlc）。',schema(),False)
]:
    TOOLS.append(_preview_tool)
    BY_NAME[_preview_tool['name']]=_preview_tool
for _extra_tool in [
    tool('fstudio_canvas_configure_window_switch', '为空动作列表 SwitchInfo 配好窗口操作（Switch/Close/Popup/Return/BackHome 等），自动校验目标页 UUID。需保存持久化。',
         schema({'ref': STR, 'oper_type': {'type': 'string', 'enum': ['Switch', 'Close', 'Popup', 'Return', 'ControlBar', 'BackHome', 'RevokeSwitch']},
                 'window_uuid': PAGE_UUID, 'trigger': {'type': 'string', 'enum': ['KeyDown', 'KeyUp']}, 'auto_popup_password': {'type': 'boolean'}}, ['ref', 'oper_type']), False),
    tool('fstudio_canvas_configure_word_switch', '为空动作列表 SwitchInfo 配好字写值/加/减按钮（支持本地 LW 与 Modbus RTU/TCP 4X，含上下限与循环）。需保存持久化。',
         schema({'ref': STR, 'mode': {'type': 'string', 'enum': ['Constant', 'Add', 'Subtract']},
                 'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295}, 'value': {'type': 'number'},
                 'min_value': {'type': 'number'}, 'max_value': {'type': 'number'},
                 'loop': {'type': 'string', 'enum': ['None', 'ForwardLoop', 'ReverseLoop']},
                 'data_type': {'type': 'string', 'enum': DATA_TYPES}, 'device_id': PAGE_UUID,
                 'station': {'type': 'integer', 'minimum': 1, 'maximum': 247}, 'trigger': {'type': 'string', 'enum': ['KeyDown', 'KeyUp']}}, ['ref', 'mode', 'address', 'value']), False),
    tool('fstudio_canvas_reorder', '按单撤销事务调整当前页控件前后层级（to_top 置顶 / to_bottom 置底 / forward 上移 / backward 下移）。需保存持久化。',
         schema({'ref': STR, 'action': {'type': 'string', 'enum': ['to_top', 'to_bottom', 'forward', 'backward']}, 'page_uuid': PAGE_UUID}, ['ref', 'action']), False),
    tool('fstudio_page_configure_popup', '设置 Basic 页的弹窗属性（is_popup/popup_position/popup_x/popup_y/标题栏/关闭按钮/独占模式）。',
         schema(dict({'uuid': PAGE_UUID}, **POPUP_FIELDS), ['uuid']), False),
    tool('fstudio_port_list', '只读列出当前工程所有串口(COM)和网口 PLC（含 device_id、波特率、IP/端口与就绪标志）。', schema(), True),
    tool('fstudio_port_configure_modbus_rtu', '配置并保存指定串口(如 COM1/COM2)为 Modbus RTU 主站(PLCID 4)，返回 device_id 供 4X 绑定。',
         schema({'port_name': STR, 'enabled': {'type': 'boolean'}, 'baud': {'type': 'integer', 'enum': [1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 187500]},
                 'data_bits': {'type': 'integer', 'enum': [7, 8]}, 'stop_bits': {'type': 'integer', 'enum': [1, 2]},
                 'parity': {'type': 'string', 'enum': ['None', 'Odd', 'Even']}, 'work_mode': {'type': 'string', 'enum': ['RS232', 'RS485_2', 'RS485_4']},
                 'default_station': {'type': 'integer', 'minimum': 1, 'maximum': 247}, 'alias': {'type': 'string', 'maxLength': 64}}, ['port_name']), False),
    tool('fstudio_port_add_modbus_tcp', '新增并保存一个网口 Modbus_TCP (PLCID 400) 从站连接，返回 device_id 供 4X 绑定。',
         schema({'ip': {'type': 'string', 'pattern': r'^\d{1,3}(\.\d{1,3}){3}$'}, 'port': {'type': 'integer', 'minimum': 1, 'maximum': 65535},
                 'default_station': {'type': 'integer', 'minimum': 1, 'maximum': 247}, 'alias': {'type': 'string', 'maxLength': 64}}, ['ip']), False),
    tool('fstudio_port_remove_ethernet_plc', '按 device_id 删除网口 PLC 连接并保存 ConnectInfo。', schema({'device_id': PAGE_UUID}, ['device_id']), False),
    tool('fstudio_address_configure_modbus_tcp', '将直接地址绑定到已配置的网口 Modbus_TCP (PLCID 400)：station 1..247，address 1..65536，Bit 地址传 bit 0..15。需保存持久化。',
         schema({'ref': STR, 'device_id': PAGE_UUID, 'station': {'type': 'integer', 'minimum': 1, 'maximum': 247},
                 'address': {'type': 'integer', 'minimum': 1, 'maximum': 65536}, 'bit': {'type': 'integer', 'minimum': 0, 'maximum': 15}}, ['ref', 'device_id', 'station', 'address']), False),
    tool('fstudio_textlib_list', '只读列出当前工程文本库的所有条目与多状态文字。', schema(), True),
    tool('fstudio_textlib_add', '向工程文本库新增多状态条目（statuses 可传字符串数组或 {sn, text/texts} 对象数组），立即保存。',
         schema({'name': STR, 'statuses': {'type': 'array', 'minItems': 1, 'maxItems': 256, 'items': {}}}, ['name', 'statuses']), False),
    tool('fstudio_textlib_remove', '按 UUID 删除文本库条目并立即保存。', schema({'id': PAGE_UUID}, ['id']), False),
    tool('fstudio_label_list', '只读列出工程符号地址标签库（名称、地址类型、寄存器、地址与缩写）。', schema(), True),
    tool('fstudio_label_add', '新增工程符号地址标签并绑定本地或 Modbus 4X 地址（立即保存）。',
         schema({'name': STR, 'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295},
                 'address_type': {'type': 'string', 'enum': ['Bit', 'Word']}, 'data_type': {'type': 'string', 'enum': DATA_TYPES + ['Bool']},
                 'device_id': PAGE_UUID, 'station': {'type': 'integer', 'minimum': 1, 'maximum': 247}, 'bit': {'type': 'integer', 'minimum': 0, 'maximum': 15},
                 'description': {'type': 'string', 'maxLength': 512}, 'group': {'type': 'string', 'maxLength': 128}, 'access_right': {'type': 'integer', 'minimum': 0, 'maximum': 2}}, ['name', 'address']), False),
    tool('fstudio_label_remove', '按 UUID 删除符号地址标签并立即保存。', schema({'id': PAGE_UUID}, ['id']), False),
    tool('fstudio_macro_list', '只读列出工程内所有 C 宏脚本元数据。', schema(), True),
    tool('fstudio_macro_get', '只读读取单个 C 宏（按 UUID 或名称）及其完整源码。', schema({'id_or_name': STR}, ['id_or_name']), True),
    tool('fstudio_macro_add', '新建工程 C 宏脚本并立即保存到 HMI\\Macro\\*.cfg。',
         schema({'name': KEY, 'source_code': {'type': 'string', 'maxLength': 262144},
                 'macro_type': {'type': 'string', 'enum': ['CommonMacro', 'SubMacro']}, 'description': {'type': 'string', 'maxLength': 512}}, ['name', 'source_code']), False),
    tool('fstudio_macro_update', '修改已有 C 宏的源码或描述（按 UUID 或名称）并标记需重编译，立即保存。',
         schema({'id_or_name': STR, 'source_code': {'type': 'string', 'maxLength': 262144}, 'description': {'type': 'string', 'maxLength': 512}}, ['id_or_name']), False),
    tool('fstudio_macro_remove', '按 UUID 或名称删除 C 宏脚本文件并保存。', schema({'id_or_name': STR}, ['id_or_name']), False),
    tool('fstudio_alarm_list', '分页只读列出工程报警库（fs2.s3db）的报警与事件条目。',
         schema({'group_id': {'type': 'integer', 'minimum': 0}, 'page': {'type': 'integer', 'minimum': 1}, 'page_size': {'type': 'integer', 'minimum': 1, 'maximum': 100}}), True),
    tool('fstudio_alarm_add', '新增位/字触发报警条目到报警数据库并标记待编译（支持本地与 Modbus 4X，可选紧急度与蜂鸣器）。',
         schema({'text': STR, 'address': {'type': 'integer', 'minimum': 0, 'maximum': 4294967295},
                 'address_type': {'type': 'string', 'enum': ['Bit', 'Word']}, 'trigger_on': {'type': 'boolean'},
                 'comparator': {'type': 'string', 'enum': ['Less', 'Greater', 'LessOrEqual', 'GreaterOrEqual', 'Equal', 'NotEqual']},
                 'threshold': {'type': 'number'}, 'data_type': {'type': 'string', 'enum': DATA_TYPES},
                 'device_id': PAGE_UUID, 'station': {'type': 'integer', 'minimum': 1, 'maximum': 247}, 'bit': {'type': 'integer', 'minimum': 0, 'maximum': 15},
                 'group_id': {'type': 'integer', 'minimum': 1}, 'urgency': {'type': 'string', 'enum': ['HIGH_LEVEL', 'NORMAL_LEVEL', 'LOW_LEVEL']},
                 'buzzer': {'type': 'boolean'}, 'texts': {'type': 'object', 'additionalProperties': {'type': 'string', 'maxLength': 500}}}, ['text', 'address']), False),
    tool('fstudio_alarm_remove', '按 UUID 从报警数据库删除条目并标记待编译。', schema({'id': PAGE_UUID}, ['id']), False),
    tool('fstudio_canvas_configure_switch_appearance', '一步配置 SwitchInfo 开关/指示灯的各状态标签文字(labels+label_style)、填充/边框颜色(colors)与状态指示寄存器(indicator)。需保存持久化。',
         schema({'ref': STR, 'labels': {}, 'label_style': SWITCH_LABEL_STYLE,
                 'colors': {'type': 'array', 'minItems': 1, 'maxItems': 32, 'items': {}},
                 'indicator': SWITCH_INDICATOR_SPEC}, ['ref']), False),
    tool('fstudio_page_set_background', '设置 Basic 页底色或渐变背景（fill_mode/background_color/foreground_color/gradient_mode/orientation/opacity）。',
         schema({'uuid': PAGE_UUID, 'fill_mode': {'type': 'string', 'enum': ['SolidColor', 'Gradient']},
                 'background_color': ARGB_COLOR, 'foreground_color': ARGB_COLOR,
                 'gradient_mode': {'type': 'string', 'enum': ['BackgroundToForeground', 'ForegroundToBackground', 'BackgroundEnds', 'ForegroundEnds', 'CornerTopLeft', 'CornerTopRight', 'CornerBottomRight', 'CornerBottomLeft']},
                 'gradient_orientation': {'type': 'string', 'enum': ['Horizontal', 'Vertical', 'DiagonalUp', 'DiagonalDown', 'CornerRadiation', 'CenterRadiation']},
                 'opacity': {'type': 'integer', 'minimum': 0, 'maximum': 100}}, ['uuid']), False),
    tool('fstudio_canvas_layout', '单撤销事务批量对齐(align_left/right/top/bottom/center_h/v)、等距分布(distribute_h/v)、等尺寸(same_width/height/size)或平移(offset)控件。需保存持久化。',
         schema({'refs': {'type': 'array', 'minItems': 1, 'maxItems': 100, 'items': STR},
                 'layout_op': {'type': 'string', 'enum': ['align_left', 'align_right', 'align_top', 'align_bottom', 'center_h', 'center_v', 'distribute_h', 'distribute_v', 'same_width', 'same_height', 'same_size', 'offset']},
                 'anchor': {'type': 'string', 'enum': ['first', 'bounds']}, 'gap': {'type': 'number', 'minimum': 0, 'maximum': 16384},
                 'width': {'type': 'number', 'minimum': 1, 'maximum': 16384}, 'height': {'type': 'number', 'minimum': 1, 'maximum': 16384},
                 'dx': {'type': 'number', 'minimum': -16384, 'maximum': 16384}, 'dy': {'type': 'number', 'minimum': -16384, 'maximum': 16384},
                 'page_uuid': PAGE_UUID}, ['refs', 'layout_op']), False),
    tool('fstudio_canvas_duplicate', '在当前页一键原地深拷贝非组控件 1..20 次并按 dx/dy 平铺（保留完整配置与样式，单撤销事务）。需保存持久化。',
         schema({'ref': STR, 'count': {'type': 'integer', 'minimum': 1, 'maximum': 20},
                 'dx': {'type': 'number', 'minimum': -16384, 'maximum': 16384}, 'dy': {'type': 'number', 'minimum': -16384, 'maximum': 16384},
                 'names': {'type': 'array', 'minItems': 1, 'maxItems': 20, 'items': KEY}, 'name_prefix': KEY, 'page_uuid': PAGE_UUID}, ['ref']), False),
    tool('fstudio_save_and_build', '一键后台保存当前工程、启动隔离编译并等至终态（默认 wait_seconds=30，最大 60），省去 save + build_start + build_status 三步调用。',
         schema({'wait_seconds': {'type': 'number', 'minimum': 0, 'maximum': 60}}), False),
]:
    TOOLS.append(_extra_tool)
    BY_NAME[_extra_tool['name']] = _extra_tool


def validate(value, spec, at='arguments'):
    """按工具 schema 校验参数；不匹配时抛出带字段路径和合法范围的 ValueError。"""
    if not spec:
        return
    typ = spec.get('type')
    # 批量声明会逐字段校验，只检查当前类型。bool 不是本协议中的数字。
    if typ == 'number':
        valid = type(value) is int or (type(value) is float and math.isfinite(value))
    elif typ == 'integer':
        valid = type(value) is int
    elif typ == 'boolean':
        valid = type(value) is bool
    elif typ == 'string':
        valid = isinstance(value, str)
    elif typ == 'object':
        valid = isinstance(value, dict)
    elif typ == 'array':
        valid = isinstance(value, list)
    else:
        valid = typ is None
    if not valid:
        raise ValueError(f'{at}: expected {typ}, got {type(value).__name__}')
    if 'enum' in spec and value not in spec['enum']:
        raise ValueError(f'{at}: value {value!r} is not supported; expected one of {spec["enum"]}')
    if isinstance(value, dict):
        min_p, max_p = spec.get('minProperties', 0), spec.get('maxProperties', 1000000)
        if not min_p <= len(value) <= max_p:
            raise ValueError(f'{at}: object property count {len(value)} outside allowed range [{min_p}, {max_p}]')
        for key in spec.get('required', ()):
            if key not in value: raise ValueError(f'{at}.{key}: required')
        properties = spec.get('properties', {})
        additional = spec.get('additionalProperties', True)
        if additional is False and not value.keys() <= properties.keys():
            extra = value.keys() - properties.keys()
            raise ValueError(f'{at}: unknown fields {sorted(extra)}; allowed {sorted(properties)}')
        for key, item in value.items():
            if key in properties:
                validate(item, properties[key], at + '.' + key)
            elif isinstance(additional, dict):
                validate(item, additional, at + '.' + key)
    elif typ == 'array':
        min_i, max_i = spec.get('minItems', 0), spec.get('maxItems', 1000000)
        if not min_i <= len(value) <= max_i:
            raise ValueError(f'{at}: array length {len(value)} outside allowed range [{min_i}, {max_i}]')
        if 'items' in spec:
            for i, item in enumerate(value): validate(item, spec['items'], f'{at}[{i}]')
    elif typ == 'string':
        min_l, max_l = spec.get('minLength', 0), spec.get('maxLength', 1000000)
        if not min_l <= len(value) <= max_l:
            raise ValueError(f'{at}: string length {len(value)} outside allowed range [{min_l}, {max_l}]')
        if 'pattern' in spec and not re.fullmatch(spec['pattern'], value):
            raise ValueError(f'{at}: invalid format (must match {spec["pattern"]})')
    elif typ in ('number', 'integer'):
        lo, hi = spec.get('minimum', -math.inf), spec.get('maximum', math.inf)
        if not lo <= value <= hi:
            raise ValueError(f'{at}: value {value} outside allowed range [{lo}, {hi}]')


class NativeBridge:
    """延迟启动的离线 DTO 桥接客户端：未调用离线工具时不常驻后台进程，意外退出后可按需重建。"""

    def __init__(self, bin_dir, lazy=True):
        self.bin_dir = Path(bin_dir)
        self.exe = HERE / 'artifacts/FStudioBridge.exe'
        self.proc = None
        self.responses = None
        self.stderr = deque(maxlen=20)
        self._lock = threading.Lock()
        if not lazy:
            self._ensure_started()

    def _ensure_started(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        for path in (self.exe, self.bin_dir / 'Flexem.Studio.Core.dll', self.bin_dir / 'Flexem.Studio.Dtos.dll'):
            if not path.is_file():
                raise RuntimeError(f'Missing runtime file: {path}')
        self.stderr = deque(maxlen=20)
        self.responses = queue.Queue()
        proc = subprocess.Popen(
            [str(self.exe), str(self.bin_dir)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', bufsize=1,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self.proc = proc
        responses = self.responses
        stderr_buf = self.stderr
        def reader():
            for line in proc.stdout:
                responses.put(line)
            responses.put(None)
        threading.Thread(target=reader, daemon=True).start()
        threading.Thread(target=lambda: stderr_buf.extend(proc.stderr), daemon=True).start()

    def call(self, op, **args):
        with self._lock:
            self._ensure_started()
            try:
                self.proc.stdin.write(_json({'op': op, 'args': args}) + '\n')
                self.proc.stdin.flush()
            except OSError as exc:
                self.close()
                raise RuntimeError(f'Native bridge write failed: {exc}')
            try:
                line = self.responses.get(timeout=30)
            except queue.Empty:
                # 传输期限无法证明提交是否发生，调用者必须先核对目标文件，不能自动重发修改。
                self.proc.kill()
                self.proc = None
                raise RuntimeError('Native bridge timed out; outcome is unknown. Inspect destination files before retrying')
            if line is None:
                err = ''.join(self.stderr)[-2000:]
                self.close()
                raise RuntimeError('Native bridge closed: ' + err)
            result = json.loads(line)
            if not result.get('ok'):
                raise RuntimeError(result.get('error', 'Native bridge failed'))
            return result['data']

    def close(self):
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError:
                pass


class FStudio:
    def canvas_render(self,file):
        return self.visible.request('task_render_canvas',file=str(self.inside(file)))

    def simulate_offline(self):
        return self.visible.request('task_simulate_offline')

    def simulate_compiled(self, build_id):
        """仅复用当前保存工程的成功编译结果；源码、输出和目标路径均在启动前重新核对。

        source_unchanged是完成编译时的记录，不能用它替代当前清单比较。生成的Bin
        可覆盖，用户temp记录保留；已有模拟器时在复制前拒绝，避免影响正在使用的输出。
        """
        state = self.builds.status(build_id)
        if state.get('status') != 'completed' or state.get('compiler_success') is not True:
            raise ValueError('Expected a completed successful native build')
        preflight = self._wait_job(self.visible.request('task_compiled_preview_preflight'))
        project = self.inside(preflight['project'])
        if project != Path(state['project']).resolve():
            raise ValueError('The successful build belongs to another active project')
        job_dir = self.builds.directory(build_id)
        snapshot = json.loads((job_dir/'snapshot.json').read_text(encoding='utf-8'))
        if Path(snapshot['source']).resolve() != project or input_manifest(project.parent) != snapshot['inputs']:
            raise ValueError('Saved project inputs differ from the successful build; rebuild first')
        outputs = job_dir/'outputs'
        manifest = json.loads((job_dir/'outputs.json').read_text(encoding='utf-8'))['files']
        if 'fshmi.bin' not in manifest or input_manifest(outputs) != manifest:
            raise ValueError('Native compiled output hashes do not match the archived manifest')
        # 在解析路径前拒绝 Bin 根的链接/联接点。仅判断解析后的路径仍在工程内不足以
        # 防止 Bin 被联接到 HMI 等源码目录；不得把生成文件写入另一个合法工程子目录。
        candidate = project.parent/'Bin'
        if candidate.exists() or candidate.is_symlink():
            info = candidate.lstat()
            if candidate.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('Compiled output Bin refuses reparse points')
            if not candidate.is_dir():
                raise ValueError('Compiled output Bin must be a directory')
            # 先扫描已有文件，再开始复制；内部链接也必须在任何旧输出被覆盖前拒绝。
            input_manifest(candidate)
        destination = self.inside(str(candidate))
        if not destination.is_relative_to(project.parent):
            raise ValueError('Compiled output destination escaped the current project')
        targets = []
        for relative in manifest:
            target = self.inside(str(destination/relative))
            if not target.is_relative_to(destination):
                raise ValueError('Compiled output file escaped the project Bin directory')
            targets.append((relative, target))
        # 全部目标先校验后写入。复制或校验失败不会启动模拟器；生成输出可由同一归档重试。
        for relative, target in targets:
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(outputs/relative,target)
        # 当前目录可能保留其他历史生成文件，逐一比对本次清单，不误删非本次文件。
        actual = input_manifest(destination)
        if any(actual.get(relative) != evidence for relative,evidence in manifest.items()):
            raise RuntimeError('Staged native output verification failed; simulator was not started')
        # 复制期间若另一客户端修改并保存工程，停止启动，保留生成输出供重新构建。
        if input_manifest(project.parent) != snapshot['inputs']:
            raise RuntimeError('Saved project changed while staging the verified outputs')
        return self.visible.request('task_simulate_compiled_offline')

    def simulator_helper_close(self):
        """关闭本宿主拥有的离线后台辅助进程，不接管外部进程。"""
        return self.visible.request('task_compiled_helper_close')

    def simulator_capture(self,file):
        return self.visible.request('task_simulator_capture',file=str(self.inside(file)))

    def simulator_close(self):
        """由已加载的新宿主核验本次离线启动归属并请求正常关闭，不提供兼容绕行。"""
        return self.visible.read('task_simulator_close')

    def simulator_close_project_preview(self):
        """仅关闭本工程的明确离线预览，支持用户在当前原生宿主中手动开启的同一工程预览。"""
        if os.name != 'nt':
            raise RuntimeError('Project preview close requires Windows')
        endpoint = json.loads(self.visible.endpoint.read_text(encoding='utf-8-sig'))
        health = self.visible.request('health')
        host_pid = endpoint.get('pid')
        if (not isinstance(host_pid, int) or isinstance(host_pid, bool) or host_pid <= 0
                or health.get('pid') != host_pid
                or endpoint.get('pipe') != 'fstudio-mcp-' + str(host_pid)):
            raise RuntimeError('Current native host identity could not be verified')
        state = self.visible.read('state')
        if state.get('status') in ('queued', 'running'):
            raise RuntimeError('Current project state is pending; no preview close was requested')
        project = self.inside(state.get('project', ''))
        if project.suffix.lower() != '.fsprj' or not project.is_file():
            raise RuntimeError('A current native workspace project is required')
        data_file = self.inside(project.parent / 'Bin' / 'fshmi.bin')
        if not data_file.is_file():
            raise RuntimeError('Current project compiled preview data is missing')
        official_executable = (self.bin / 'FSGUI.exe').resolve()
        if not official_executable.is_file():
            raise RuntimeError('Installed official preview executable is missing')
        # 参数只经当前宿主和工作区路径产生，传给子进程私有环境变量；不拼接用户文本到代码。
        environment = os.environ.copy()
        environment.update(FSTUDIO_PROJECT_CLOSE_HOST_PID=str(host_pid),
                           FSTUDIO_PROJECT_CLOSE_OFFICIAL_EXE=str(official_executable),
                           FSTUDIO_PROJECT_CLOSE_DATA_FILE=str(data_file))
        script = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$taskHostId = [int]$env:FSTUDIO_PROJECT_CLOSE_HOST_PID
$taskOfficial = [IO.Path]::GetFullPath($env:FSTUDIO_PROJECT_CLOSE_OFFICIAL_EXE)
$taskDataFile = [IO.Path]::GetFullPath($env:FSTUDIO_PROJECT_CLOSE_DATA_FILE)
$taskMatches = @(Get-CimInstance Win32_Process -Filter "Name='FSGUI.exe'" | Where-Object {
    $taskInfo = $_
    if ($taskInfo.ParentProcessId -ne $taskHostId -or [string]::IsNullOrWhiteSpace($taskInfo.ExecutablePath)) { return $false }
    if ([IO.Path]::GetFullPath($taskInfo.ExecutablePath) -ine $taskOfficial) { return $false }
    $taskDataMatches = [regex]::Matches([string]$taskInfo.CommandLine, '<UserPrjDat>([^<>]+)</UserPrjDat>')
    $taskModeMatches = [regex]::Matches([string]$taskInfo.CommandLine, '<RunMode>([^<>]+)</RunMode>')
    if ($taskDataMatches.Count -ne 1 -or $taskModeMatches.Count -ne 1) { return $false }
    if ($taskModeMatches[0].Groups[1].Value -cne 'SimPlc') { return $false }
    return [IO.Path]::GetFullPath($taskDataMatches[0].Groups[1].Value) -ieq $taskDataFile
})
if ($taskMatches.Count -eq 0) {
    @{status='no_matching_project_preview';close_requested=$false;host_pid=$taskHostId} | ConvertTo-Json -Compress
    exit 0
}
if ($taskMatches.Count -ne 1) { throw 'Multiple matching project previews; no window was closed' }
$taskInfo = $taskMatches[0]
$taskRuntime = Get-Process -Id $taskInfo.ProcessId -ErrorAction Stop
# 再次核验创建时间，避免元数据读取与关闭之间 PID 被其他新进程复用。
if ([Math]::Abs(($taskInfo.CreationDate.ToUniversalTime() - $taskRuntime.StartTime.ToUniversalTime()).TotalSeconds) -gt 0.05) { throw 'Preview process identity changed' }
if (-not $taskRuntime.CloseMainWindow()) { throw 'The verified preview has no normal main-window close route' }
@{status='close_requested';close_requested=$true;process_id=$taskInfo.ProcessId;host_pid=$taskHostId;executable=$taskOfficial;project_data=$taskDataFile;run_mode='SimPlc';forced_termination=$false;process_exit_verified=$false} | ConvertTo-Json -Compress
'''
        encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive',
                                 '-EncodedCommand', encoded], env=environment,
                                capture_output=True, text=True, encoding='utf-8', timeout=15,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError('Project preview close was refused: ' + result.stderr.strip())
        response = json.loads(result.stdout.strip())
        response['project'] = str(project)
        return response

    def public_page_open(self):
        """打开原生管理器指定的唯一公共页，不接收任意页面身份。"""
        return self.visible.request('page_open_public')

    def canvas_configure_switch_action(self, ref, action_type):
        """透传宿主既有初始化器；不增加保留页修改或交互命令权限。"""
        return self.visible.request('page_configure_switch_action', ref=ref, action_type=action_type)

    def __init__(self, workspace, bin_dir):
        self.workspace = workspace.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.bin = bin_dir.resolve()
        self.templates = self.bin.parent / 'Template/HMI/zh'
        self._page_ids = {}
        self.native = NativeBridge(self.bin)
        self.visible = VisibleHost(HERE/'artifacts/visible-host/endpoint.json')
        self.builds = IsolatedBuildManager(HERE,self.workspace,self.bin)

    def inside(self, path):
        path = Path(path)
        if not path.is_absolute(): path = self.workspace / path
        path = path.resolve()
        if not path.is_relative_to(self.workspace) or path == self.workspace:
            raise ValueError('Project path must be inside the configured workspace')
        return path

    def project(self, value):
        path = self.inside(value)
        if path.suffix == '.fsprj': path = path.parent
        if not path.is_dir() or len(list(path.glob('*.fsprj'))) != 1:
            raise ValueError('Expected one .fsprj file in an existing project directory')
        self.inside(path / 'HMI/System/ConnectInfo.cfg')
        return path

    @staticmethod
    def model_name(name):
        if not re.fullmatch(r'F[0-9][A-Za-z0-9_-]{1,40}', name): raise ValueError('Invalid HMI model name')
        return name

    @staticmethod
    def file_name(name):
        if any(x in name for x in '<>:"/\\|?*') or name.endswith((' ', '.')) or name in ('.', '..') or any(ord(c) < 32 for c in name):
            raise ValueError('Invalid project name')
        if re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?', name): raise ValueError('Reserved project name')
        return name

    def _template(self, model):
        path = self.templates / (self.model_name(model) + '.tpl')
        if not path.is_file(): raise ValueError('Installed model template not found')
        return path

    def list_models(self):
        models = []
        try:
            with os.scandir(self.templates) as entries:
                templates = sorted((entry for entry in entries if re.fullmatch(r'F[0-9].*\.tpl', entry.name, re.I)),
                                   key=lambda entry: entry.name.casefold())
        except FileNotFoundError:
            return {'models': []}
        for tpl in templates:
            try:
                if not tpl.is_file():
                    continue
                stat = tpl.stat()
                dims = _template_size(tpl.path, stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns)
                if dims:
                    models.append({'model': Path(tpl.name).stem, 'width': dims[0], 'height': dims[1]})
            except (FileNotFoundError, zipfile.BadZipFile, ET.ParseError, UnicodeError, ValueError, TypeError):
                continue
        return {'models': models}

    def _device_info(self, project):
        r = ET.parse(self.inside(project / 'HMI/System/ConnectInfo.cfg')).getroot()
        devices = {e.text for e in r.iter(NAMESPACE+'DeviceId') if e.text}
        return r.findtext(NAMESPACE+'DeviceId'), devices, r.findtext(NAMESPACE+'Name')

    def _page_id(self, file):
        """按内容复用页号，即使同大小文件保留原始时间戳也能识别变动。"""
        if file.stat().st_size > 8 * 1024 * 1024:
            return int(ET.parse(file).getroot().findtext(NAMESPACE + 'Id', '0'))
        data = file.read_bytes()
        digest = hashlib.sha256(data).digest()
        if digest not in self._page_ids:
            page_id = int(ET.fromstring(data).findtext(NAMESPACE + 'Id', '0'))
            if len(self._page_ids) >= 1024:
                self._page_ids.pop(next(iter(self._page_ids)))
            self._page_ids[digest] = page_id
        return self._page_ids[digest]

    def _page_entries(self, project):
        """全目录检查重复 ID，缓存只存摘要和页号。"""
        for file in sorted(self.inside(project / 'HMI/Frame/Basic').glob('*.wcfg')):
            file = self.inside(file)
            page_id = self._page_id(file)
            if 0 < page_id < 29000:
                yield file, page_id

    def page_files(self, project):
        return [file for file, _ in self._page_entries(project)]

    def find_page(self, project, page_id):
        matches = [file for file, current in self._page_entries(project) if current == page_id]
        if len(matches) != 1: raise ValueError(f'Expected one page for ID {page_id}; found {len(matches)}')
        return matches[0]

    @contextmanager
    def lock(self, project):
        marker = self.inside(project / '.fstudio-mcp.lock')
        try: fd = os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError: raise RuntimeError('Another MCP edit owns this project lock')
        try:
            with os.fdopen(fd, 'w') as f: f.write(str(os.getpid()))
            yield
        finally: marker.unlink(missing_ok=True)

    def create_project(self, name, model):
        dest = self.inside(self.file_name(name)); template = self._template(model)
        if dest.exists(): raise ValueError('Project destination already exists; choose another name')
        stage = self.inside('.create-' + uuid.uuid4().hex)
        stage.mkdir()
        try:
            with zipfile.ZipFile(template, metadata_encoding='gbk') as z:
                if sum(i.file_size for i in z.infolist()) > 256 * 1024 * 1024: raise ValueError('Template exceeds size limit')
                for info in z.infolist():
                    target = (stage / info.filename).resolve()
                    if not target.is_relative_to(stage): raise ValueError('Unsafe archive path')
                    if info.is_dir(): target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with z.open(info) as source, target.open('xb') as output: shutil.copyfileobj(source, output)
            entries = list(stage.glob('*.fsprj'))
            if len(entries) != 1: raise ValueError('Model template contains an ambiguous project entry')
            entries[0].rename(stage / (name + '.fsprj'))
            first = self.find_page(stage, 1)
            summary = self.native.call('read_page', path=str(first))
            local, _, actual_model = self._device_info(stage)
            if actual_model != model: raise ValueError('Model template identity mismatch')
            stage.rename(dest)
            return {'project': str(dest), 'entry': str(dest / (name+'.fsprj')), 'model': model,
                    'local_device_id': local, 'initial_page': summary, 'validation': 'native_deserialization_only'}
        finally:
            if stage.exists():
                assert stage.resolve().is_relative_to(self.workspace)
                shutil.rmtree(stage)

    def read_page(self, project, page_id):
        folder = self.project(project); path = self.find_page(folder, page_id)
        result = self.native.call('read_page', path=str(path)); result['file'] = str(path); return result

    def list_pages(self, project):
        folder = self.project(project); pages = []
        for file in self.page_files(folder):
            p = self.native.call('read_page', path=str(file), include_widgets=False)
            p.pop('widgets', None)  # 旧版桥接仍会返回控件。
            p['file'] = str(file)
            pages.append(p)
        return {'pages': pages, 'scope': 'application_pages'}

    def add_page(self, project, name):
        folder = self.project(project)
        with self.lock(folder):
            existing = self.list_pages(str(folder))['pages']
            if any(p['name'] == name for p in existing): raise ValueError('Page name already exists')
            new_id = max(p['id'] for p in existing) + 1
            if new_id >= 29000: raise ValueError('Application page ID range exhausted')
            source = Path(existing[0]['file']); new_uuid = str(uuid.uuid4())
            dest = self.inside(source.parent / (new_uuid+'.wcfg')); temp = dest.with_suffix('.mcp-staging')
            try:
                result = self.native.call('apply_page', input=str(source), output=str(temp), page_name=name, new_page_id=new_id, new_page_uuid=new_uuid)
                temp.rename(dest); result['file'] = str(dest); return result
            finally: temp.unlink(missing_ok=True)

    def _widgets(self, specs, page, project):
        local_id, devices, _ = self._device_info(project)
        names = set()
        for spec in specs:
            if spec['name'] in names: raise ValueError('Duplicate widget name in batch')
            names.add(spec['name'])
            if spec['x'] + spec['width'] > page['width'] or spec['y'] + spec['height'] > page['height']:
                raise ValueError(f"Widget {spec['name']} exceeds page bounds")
            if spec['kind'] == 'text' and 'text' not in spec: raise ValueError('Text widget requires text')
            if spec['kind'] == 'numeric_display':
                if 'address' not in spec: raise ValueError('Numeric widget requires address')
                spec.setdefault('device_id', local_id); spec.setdefault('register_id', 65791)
                if spec['device_id'] not in devices: raise ValueError('Unknown device ID; configure the device in the project first')
                if spec['register_id'] == 65791 and spec['device_id'] != local_id: raise ValueError('LW register requires the local device')
                if spec['register_id'] == 65540 and (spec['device_id'] == local_id or not 1 <= spec['address'] <= 65536):
                    raise ValueError('Modbus holding register requires an existing PLC device and a 1-based address in 1..65536')
        return specs

    def upsert_widgets(self, project, page_id, widgets):
        folder = self.project(project)
        with self.lock(folder):
            path = self.find_page(folder, page_id); before = path.read_bytes()
            page = self.native.call('read_page', path=str(path), include_widgets=False)
            specs = self._widgets(widgets, page, folder)
            temp = self.inside(path.with_suffix('.'+uuid.uuid4().hex+'.mcp-staging'))
            try:
                start = time.perf_counter()
                result = self.native.call('apply_page', input=str(path), output=str(temp), widgets=specs)
                if path.read_bytes() != before: raise RuntimeError('Page changed outside MCP; destination was not overwritten')
                backup_dir = self.inside(folder / '.mcp-backups'); backup_dir.mkdir(exist_ok=True)
                backup = backup_dir / (path.stem+'.'+uuid.uuid4().hex+'.wcfg'); backup.write_bytes(before)
                os.replace(temp, path)
                result.update(file=str(path), backup=str(backup), elapsed_ms=round((time.perf_counter()-start)*1000, 2), native_roundtrip_verified=True)
                return result
            finally: temp.unlink(missing_ok=True)

    def validate_project(self, project):
        folder = self.project(project); problems = []; seen_pages = set(); seen_uuid = set(); native_reads = 0
        _, devices, model = self._device_info(folder)
        for file in self.page_files(folder):
            try: page = self.native.call('read_page', path=str(file)); native_reads += 1
            except Exception as e:
                problems.append({'file': str(file), 'error': str(e)}); continue
            if page['id'] in seen_pages: problems.append({'file': str(file), 'error': 'Duplicate page ID'})
            seen_pages.add(page['id'])
            for item in [page] + page['widgets']:
                key = item.get('uuid', item.get('id'))
                if key in seen_uuid: problems.append({'file': str(file), 'error': 'Duplicate page/widget UUID', 'uuid': key})
                seen_uuid.add(key)
            for w in page['widgets']:
                b = w.get('bounds')
                if b and all(type(b.get(k)) in (int, float) for k in ('x','y','width','height')):
                    if b['x'] < 0 or b['y'] < 0 or b['width'] <= 0 or b['height'] <= 0 or b['x']+b['width'] > page['width'] or b['y']+b['height'] > page['height']:
                        problems.append({'file': str(file), 'widget': w['name'], 'error': 'Out-of-bounds component'})
                a = w.get('address')
                if a and a['device_id'] not in devices: problems.append({'file': str(file), 'widget': w['name'], 'error': 'Unknown device reference'})
        return {'valid': not problems, 'model': model, 'native_pages_read': native_reads, 'scope': 'application_pages',
                'diagnostics': problems, 'compiler': 'not_run', 'simulation': 'not_run', 'hardware': 'not_run'}

    def catalog(self, **args):
        return self.native.call('catalog', **args)

    def visible_state(self):
        return self.visible.read('state')

    def visible_start(self, wait_seconds=0):
        return self.visible.start(self.bin, wait_seconds=wait_seconds)

    def _project_devices(self, project_dir):
        cfg = project_dir / 'HMI/System/ConnectInfo.cfg'
        if not cfg.is_file():
            return {}
        root = ET.parse(cfg).getroot()
        ports = []
        for p in root.findall(f'.//{NAMESPACE}LocalConnectionInfo/{NAMESPACE}Ports/{NAMESPACE}PortInfo'):
            used = (p.findtext(NAMESPACE + 'IsUsed') or 'false').lower() == 'true'
            plc_id = int(p.findtext(NAMESPACE + 'PLCID') or '0')
            plc_name = p.findtext(NAMESPACE + 'PLCName') or ''
            mode = p.findtext(NAMESPACE + 'Mode') or 'Master'
            row = {
                'port': p.findtext(NAMESPACE + 'PortName') or '',
                'device_id': p.findtext(NAMESPACE + 'DeviceId') or '',
                'is_used': used,
                'plc_id': plc_id,
                'plc_name': plc_name,
                'mode': mode,
                'baud': int(p.findtext(NAMESPACE + 'Baud') or '0'),
                'default_station': int(p.findtext(NAMESPACE + 'DefaultStation') or '1'),
                'modbus_rtu_ready': used and plc_id == 4 and plc_name == 'Modbus RTU' and mode == 'Master',
            }
            if used or plc_id == 4:
                ports.append(row)
        eth = []
        for e in root.findall(f'.//{NAMESPACE}EthernetConnectionInfo/{NAMESPACE}InternetPLCInfos/{NAMESPACE}InternetPLCInfo'):
            plc_id = int(e.findtext(NAMESPACE + 'PLCID') or '0')
            ip = e.findtext(f'{NAMESPACE}IPAddressInputInfo/{NAMESPACE}Fixed') or ''
            tcp_port = e.findtext(f'{NAMESPACE}IPPort/{NAMESPACE}Constant') or ''
            use_addr_station = (e.findtext(NAMESPACE + 'UseAddressStation') or 'false').lower() == 'true'
            eth.append({
                'alias': e.findtext(NAMESPACE + 'DeviceAlias') or '',
                'device_id': e.findtext(NAMESPACE + 'DeviceId') or '',
                'plc_id': plc_id,
                'plc_name': e.findtext(NAMESPACE + 'PLCName') or '',
                'ip': ip,
                'port': tcp_port,
                'default_station': int(e.findtext(NAMESPACE + 'DefaultStation') or '1'),
                'modbus_tcp_ready': plc_id == 400 and not use_addr_station and bool(ip),
            })
        return {
            'model': root.findtext(NAMESPACE + 'Name'),
            'color_depth': int(root.findtext(NAMESPACE + 'AdjustedColor') or '0') or None,
            'local_device_id': root.findtext(NAMESPACE + 'DeviceId'),
            'serial_ports': ports,
            'ethernet_plcs': eth,
        }

    def session_overview(self):
        """单次调用汇总工作区、宿主、活动工程、页面及通信设备上下文，减少开场多轮查询。"""
        projects = []
        if self.workspace.is_dir():
            for child in sorted(self.workspace.iterdir()):
                if not child.is_dir() or child.name.startswith('.'):
                    continue
                entries = list(child.glob('*.fsprj'))
                if len(entries) == 1:
                    utf16_len = len(str(child.resolve()).encode('utf-16-le')) // 2
                    projects.append({'name': child.name, 'entry': str(entries[0]), 'path_utf16_len': utf16_len, 'path_ok': utf16_len <= 90})
        addin_dir = HERE / 'artifacts/visible-addin'
        overview = {
            'api_version': API_VERSION,
            'workspace': str(self.workspace),
            'fstudio_bin': str(self.bin),
            'addin_installed': (addin_dir / 'FStudioMcp.addin').is_file() and (addin_dir / 'FStudioMcp.Visible.dll').is_file(),
            'pending_host_restart': (addin_dir / 'pending-update.json').is_file(),
            'workspace_projects': projects,
            'host_running': False,
            'host': None,
            'active_project': None,
            'pages_summary': None,
            'active_canvas': None,
        }
        try:
            health = self.visible.request('health')
        except RuntimeError as exc:
            overview['host_note'] = str(exc)
            return overview
        overview['host_running'] = True
        host_ws = health.get('workspace', '')
        overview['host'] = {
            'pid': health.get('pid'),
            'version': health.get('version'),
            'version_match': health.get('version') == API_VERSION,
            'workspace': host_ws,
            'workspace_match': bool(host_ws) and Path(host_ws).resolve() == self.workspace,
            'features': health.get('features', []),
        }
        combined = 'session_summary' in overview['host']['features']
        try:
            state = self.visible.read('session_summary' if combined else 'state')
        except RuntimeError as exc:
            overview['host_note'] = str(exc)
            return overview
        if isinstance(state, dict) and state.get('job_id') and state.get('status') in ('queued', 'running'):
            overview.update(job_id=state['job_id'], status=state['status'],
                            host_note='查询尚未完成，请用 fstudio_visible_job 续查此 job_id。')
            return overview
        project_file = state.get('project') if isinstance(state, dict) else None
        if not project_file:
            return overview
        project_path = Path(project_file).resolve()
        active = {'file': str(project_path), 'name': project_path.parent.name}
        try:
            active.update(self._project_devices(project_path.parent))
        except Exception as exc:
            active['device_parse_error'] = str(exc)
        overview['active_project'] = active
        if combined:
            for key in ('pages_error', 'canvas_error'):
                if key in state:
                    overview[key] = state[key]
        try:
            pages_info = state if combined else self.visible.read('pages_list')
            pages = pages_info.get('pages') if isinstance(pages_info, dict) else None
            if pages is not None:
                overview['pages_summary'] = [
                    {'uuid': p.get('uuid'), 'id': p.get('id'), 'name': p.get('name'), 'type': p.get('type'),
                     'width': p.get('width'), 'height': p.get('height'), 'opened': p.get('opened'), 'dirty': p.get('dirty')}
                    for p in pages if p.get('type') in ('Basic', 'Public') and int(p.get('id', 0)) < 29000
                ]
        except RuntimeError:
            pass
        try:
            snap = state.get('canvas') if combined else self.visible.read('drawing_snapshot', limit=1)
            if isinstance(snap, dict) and 'page' in snap:
                overview['active_canvas'] = {
                    'page': snap['page'],
                    'total_widgets': snap.get('total_count'),
                    'duplicate_name_count': snap.get('duplicate_name_count'),
                    'dirty': snap.get('dirty'),
                }
        except RuntimeError:
            pass
        return overview

    def drawing_tools(self, query=''):
        """优先从运行中宿主读取真实绘图工具与属性枚举；未启动宿主时返回已验证的常用工具速查表。"""
        query = (query or '').strip()
        try:
            return self.visible.read('drawing_tools', query=query)
        except RuntimeError:
            baseline = [
                {'name': 'StaticTextTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.StaticTextTool', 'status': 'supported', 'note': '静态文字，批量创建须提供非空白 text'},
                {'name': 'RectangleTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.RectangleTool', 'status': 'supported', 'note': '矩形卡片/底板/分割线'},
                {'name': 'EllipseTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.EllipseTool', 'status': 'supported', 'note': '椭圆/圆点（禁止读 EllipseInfo.Normal）'},
                {'name': 'LineTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.LineTool', 'status': 'supported', 'note': '直线'},
                {'name': 'NumericCharTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.NumericCharTool', 'status': 'supported', 'note': '数值显示/输入，tool_properties.OperationAttrib 可选 NumericDisplay/NumericInput'},
                {'name': 'SwitchTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.SwitchTool', 'status': 'supported', 'note': '按钮与状态指示灯通用控件：开关设 IsIndicator=false(默认)，指示灯设 IsIndicator=true，支持 switch_labels/colors/indicator/bit/window/word_switch'},
                {'name': 'StaticPictureTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.StaticPictureTool', 'status': 'supported', 'note': '静态图片，配合 fstudio_import_image(repair_origin=true)'},
                {'name': 'BarTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.BarTool', 'status': 'supported', 'note': '柱状图/扇形进度弧(Sector)，量程属性拼写为 Minimun/Maximun'},
                {'name': 'MeterTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.MeterTool', 'status': 'supported', 'note': '指针仪表'},
                {'name': 'TrendChartTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.TrendChartTool', 'status': 'supported', 'note': '趋势图（须先配 PauseAddress，Direction 用 LeftToRight）'},
                {'name': 'DiskCurveTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.DiskCurveTool', 'status': 'supported', 'note': '圆盘曲线（配合 fstudio_disk_bind_sampling）'},
                {'name': 'AlertAndEventTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.AlertAndEventTool', 'status': 'supported', 'note': '报警与事件显示列表（配合 fstudio_alarm_*）'},
                {'name': 'RecipeDisplayTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.RecipeDisplayTool', 'status': 'supported', 'note': '配方显示'},
                {'name': 'HistoryDataTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.HistoryDataTool', 'status': 'supported', 'note': '历史数据显示'},
                {'name': 'OperateLogTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.OperateLogTool', 'status': 'supported', 'note': '操作日志'},
                {'name': 'QRCodeTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.QRCodeTool', 'status': 'supported', 'note': '二维码显示'},
                {'name': 'PieChartTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.PieChartTool', 'status': 'supported', 'note': '饼图'},
                {'name': 'XYChartTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.XYChartTool', 'status': 'supported', 'note': 'XY 曲线'},
                {'name': 'SwitchChangeTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.SwitchChangeTool', 'status': 'supported', 'note': '多状态字切换/下拉开关'},
                {'name': 'PopupWindowTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.PopupWindowTool', 'status': 'supported', 'note': '弹出窗口容器'},
                {'name': 'SingleSelectorTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.SingleSelectorTool', 'status': 'supported', 'note': '单选列表框'},
                {'name': 'SlidingTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.SlidingTool', 'status': 'supported', 'note': '滑动输入开关'},
                {'name': 'TableTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.TableTool', 'status': 'supported', 'note': '表格背景'},
                {'name': 'UserRightsBrowserTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.UserRightsBrowserTool', 'status': 'supported', 'note': '用户权限浏览器'},
                {'name': 'CameraTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.CameraTool', 'status': 'compiler_rejected'},
                {'name': 'DataTransmissionTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.DataTransmissionTool', 'status': 'compiler_rejected'},
                {'name': 'PipeTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.PipeTool', 'status': 'compiler_rejected'},
                {'name': 'SliderTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.SliderTool', 'status': 'compiler_rejected'},
                {'name': 'StopWatchTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.StopWatchTool', 'status': 'compiler_rejected'},
                {'name': 'StreamingMediaTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.StreamingMediaTool', 'status': 'compiler_rejected'},
                {'name': 'TimePieceTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.TimePieceTool', 'status': 'compiler_rejected'},
                {'name': 'TimerTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.TimerTool', 'status': 'compiler_rejected'},
                {'name': 'WindowSelectorTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.WindowSelectorTool', 'status': 'guarded_unsupported'},
                {'name': 'WebCameraTool', 'full_name': 'Flexem.Studio.GraphicsDesigner.Tools.WebCameraTool', 'status': 'not_passed'},
            ]
            if query:
                q = query.lower()
                baseline = [t for t in baseline if q in t['name'].lower() or q in t['full_name'].lower() or q in t.get('note', '').lower()]
            return {'tools': baseline, 'count': len(baseline), 'source': 'offline_baseline',
                    'note': 'FStudio 宿主未启动；启动宿主后可获取全部 50+ 原生工具及实时 tool_properties 枚举值。'}

    @staticmethod
    def check_native_project_directory(directory):
        """按原生 UTF-16 长度限制拒绝超长目录，避免不可交互的系统提示阻塞宿主。"""
        length = len(str(directory).encode('utf-16-le')) // 2
        if length > 90:
            raise ValueError(f'FStudio project directory exceeds native 90-character limit ({length}); use a shorter workspace or project name')

    def visible_create_project(self, name, model):
        """校验目标后提交原生创建任务；路径超限时不写文件、不调用宿主。"""
        self.file_name(name)
        dest = self.inside(name)
        self.check_native_project_directory(dest)
        if dest.exists(): raise ValueError('Destination already exists')
        with zipfile.ZipFile(self._template(model),metadata_encoding='gbk') as template:
            xml = template.read('HMI/System/ConnectInfo.cfg').decode('utf-8-sig')
        return self.visible.request('create_project',name=name,model=model,template_xml=xml)

    def visible_output(self):
        return self.visible.read('output')

    def visible_close_project(self, discard_unsaved=False):
        return self.visible.request('close_project', discard_unsaved=bool(discard_unsaved))

    def model_inspect(self, **args):
        return self.visible.read('inspect_object', **args)

    def model_get(self, **args):
        return self.visible.read('read_member', **args)

    def model_set(self, **args):
        return self.visible.request('set_member', **args)

    def model_set_many(self, changes):
        return self.visible.request('set_members', changes=changes)

    def model_get_many(self, reads):
        """一次提交独立读取，由宿主在同一个 UI 调度中取得当前值。"""
        return self.visible.read('read_members', reads=reads)

    def model_apply_many(self, refs, properties):
        """提前限制展开量，宿主再检查实际对象归属、别名重复及属性转换。"""
        if len(set(refs)) != len(refs):
            raise ValueError('Duplicate model reference')
        members = [entry['member'] for entry in properties]
        if len(set(members)) != len(members):
            raise ValueError('Duplicate property path')
        if len(refs) * len(properties) > 200:
            raise ValueError('Expanded batch exceeds 200 properties')
        return self.visible.request('apply_members', refs=refs, properties=properties)

    def canvas_snapshot(self, **args):
        """紧凑读取布局；返回实际原生尺寸，供生成结果核对及增量修改。"""
        return self.visible.read('drawing_snapshot', **args)

    def canvas_create_many(self, widgets, presets=None, page_uuid=None):
        """先在本地展开声明并复验，再只提交一次有副作用的宿主操作。"""
        expanded = expand_widgets(widgets, presets)
        for widget in expanded:
            validate(widget, CANVAS_WIDGET)
        args = {'widgets': expanded}
        if page_uuid is not None:
            args['page_uuid'] = page_uuid
        return self.visible.request('drawing_create_many', **args)

    def model_call(self, **args):
        return self.visible.request('invoke_method', **args)

    def model_create(self, **args):
        return self.visible.request('native_factory', **args)

    def canvas_prepare(self, **args):
        normalized = dict(args)
        if 'tool' in normalized:
            normalized['tool'] = normalize_tool_name(normalized['tool'])
        return self.visible.request('drawing_prepare', **normalized)

    def canvas_commit(self, **args):
        return self.visible.request('drawing_commit', **args)

    def canvas_discard(self, draft_id):
        return self.visible.request('drawing_discard', draft_id=draft_id)

    def canvas_graphic_remove(self, ref):
        return self.visible.request('drawing_remove_graphic', ref=ref)

    def canvas_remove_many(self, refs, page_uuid=None):
        """先在本地拒绝重复句柄，再交给宿主在一个原生撤销事务中原子删除。"""
        if len(set(refs)) != len(refs):
            raise ValueError('Duplicate model reference in refs')
        args = {'refs': refs}
        if page_uuid is not None:
            args['page_uuid'] = page_uuid
        return self.visible.request('drawing_remove_many', **args)

    def canvas_state(self):
        return self.visible.read('drawing_state')

    def canvas_show(self):
        return self.visible.request('drawing_show_canvas')

    def address_configure_local(self, **args):
        return self.visible.request('drawing_configure_local_address', **args)

    def address_configure_modbus_rtu(self, ref, device_id, station, address, bit=None):
        """交给原生宿主验证设备、地址归属和完整4X身份；不保存、不接触串口。"""
        arguments = {'ref': ref, 'device_id': device_id, 'station': station, 'address': address}
        if bit is not None:
            arguments['bit'] = bit
        return self.visible.request('drawing_configure_modbus_rtu_address', **arguments)

    def numeric_configure_zoom(self, ref, gain, offset, decimal_scaling):
        """完整构造原生Zoom及两个常量子模型，实际缩放组合须由离线验证确定。"""
        return self.visible.request('drawing_configure_numeric_zoom', ref=ref, gain=gain, offset=offset, is_decimal_scaling=decimal_scaling)

    def numeric_configure_limits(self, ref, min, max, use_limit):
        """先选择DataType再初始化完整常量上下限；原生持久化要求use_limit为true。"""
        return self.visible.request('drawing_configure_numeric_limits', ref=ref, min=min, max=max, use_limit=use_limit)

    def add_language(self, culture):
        culture = (culture or '').strip()
        if not culture or len(culture) > 64:
            raise ValueError('culture must be a non-empty .NET culture name, e.g. ja-JP')
        return self.visible.request('page_add_language', culture=culture)

    def add_user_level(self, level, password=None, description=None):
        args = {'level': level}
        if password is not None: args['password'] = password
        if description is not None: args['description'] = description
        return self.visible.request('page_add_user_level', **args)

    def add_plan_task(self, description, enable=None, days=None, start_address=None, enable_address=None):
        args = {'description': description}
        if enable is not None: args['enable'] = enable
        if days is not None: args['days'] = days
        if start_address is not None: args['start_address'] = start_address
        if enable_address is not None: args['enable_address'] = enable_address
        return self.visible.request('page_add_plan_task', **args)

    def add_user_permission(self, name, password=None, logout_time=None, full_permission=None, permission_text=None):
        args = {'name': name}
        if password is not None: args['password'] = password
        if logout_time is not None: args['logout_time'] = logout_time
        if full_permission is not None: args['full_permission'] = full_permission
        if permission_text is not None: args['permission_text'] = permission_text
        return self.visible.request('page_add_user_permission', **args)

    def set_home_window(self, uuid, init_window=None):
        args = {'uuid': uuid}
        if init_window is not None: args['init_window'] = init_window
        return self.visible.request('page_set_home_window', **args)

    def add_plc_control(self, control_type, index=None, effective_window=None, trigger_address=None):
        args = {'control_type': control_type}
        if index is not None: args['index'] = index
        if effective_window is not None: args['effective_window'] = effective_window
        if trigger_address is not None: args['trigger_address'] = trigger_address
        return self.visible.request('page_add_plc_control', **args)

    def add_monitor_register(self, alias, id=None, address=None):
        args = {'alias': alias}
        if id is not None: args['id'] = id
        if address is not None: args['address'] = address
        return self.visible.request('page_add_monitor_register', **args)

    def set_extended_setting(self, audit_trail=None, record_login_success=None, record_login_failed=None, jpeg_quality=None):
        args = {}
        if audit_trail is not None: args['audit_trail'] = audit_trail
        if record_login_success is not None: args['record_login_success'] = record_login_success
        if record_login_failed is not None: args['record_login_failed'] = record_login_failed
        if jpeg_quality is not None: args['jpeg_quality'] = jpeg_quality
        if not args: raise ValueError('at least one setting is required')
        return self.visible.request('page_set_extended_setting', **args)

    def set_global_setting(self, show_network_icon=None, backlit_enabled=None, backlit_time=None, backlit_ratio=None):
        args = {}
        if show_network_icon is not None: args['show_network_icon'] = show_network_icon
        if backlit_enabled is not None: args['backlit_enabled'] = backlit_enabled
        if backlit_time is not None: args['backlit_time'] = backlit_time
        if backlit_ratio is not None: args['backlit_ratio'] = backlit_ratio
        if not args: raise ValueError('at least one setting is required')
        return self.visible.request('page_set_global_setting', **args)

    def sampling_list(self):
        return self.visible.read('page_sampling_list')

    def sampling_remove(self, sample_id):
        return self.visible.request('page_sampling_remove', sample_id=sample_id)

    def sampling_update(self, sample_id, name=None, cycle_ms=None):
        args = {'sample_id': sample_id}
        if name is not None: args['name'] = name
        if cycle_ms is not None: args['cycle_ms'] = cycle_ms
        return self.visible.request('page_sampling_update', **args)

    def import_image(self, ref, file, repair_origin=False):
        """向空图片控件导入本地文件，校验失败或同名内容冲突时保留工程资源。

        ref 为当前画布或草稿句柄；file 为支持的图片路径。repair_origin 为真时
        保存、重开并修补原生来源字段，返回导入结果；无效参数通过异常拒绝。
        """
        path = Path(file).resolve()
        if not path.is_file():
            raise ValueError(f'image file not found: {path}')
        if path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError('image exceeds the 8 MiB import limit')
        data = path.read_bytes()
        if not (data.startswith(b'\x89PNG\r\n\x1a\n') or data.startswith(b'\xff\xd8\xff')
                or data.startswith(b'GIF87a') or data.startswith(b'GIF89a') or data.startswith(b'BM')):
            raise ValueError('unsupported image format; expected PNG, JPG, GIF or BMP')
        state = self.visible.read('state')
        project_file = state.get('project') if isinstance(state, dict) else None
        if not project_file:
            raise RuntimeError('No active project; open the target project before importing an image')
        project_dir = Path(project_file).resolve().parent
        import_dir = project_dir / 'HMI' / 'Lib' / 'ImportImage'
        target = import_dir / path.name
        normal = self.visible.read('read_member', ref=ref, member='NormalInfo')
        normal_ref = normal.get('value', {}).get('$ref') if isinstance(normal, dict) else None
        if not normal_ref:
            raise ValueError('ref does not expose a NormalInfo object; expected a StaticPictureInfo handle')
        existing = self.visible.read('read_member', ref=normal_ref, member='ImageImportPath')
        existing_path = existing.get('value') if isinstance(existing, dict) else None
        if existing_path:
            raise ValueError('this picture already imports a file; import into an empty StaticPicture control')
        # 先校验控件，再创建文件；已有同名资源只能复用相同内容，不能覆盖其他控件的图片。
        if target.resolve() != path:
            if target.exists():
                if target.read_bytes() != data:
                    raise ValueError('destination image already exists with different content; use a different file name')
            else:
                import_dir.mkdir(parents=True, exist_ok=True)
                # 排他创建防止校验之后其他请求写入同名文件。
                with target.open('xb') as stream:
                    stream.write(data)
        job = self.visible.request('set_members', changes=[
            {'ref': normal_ref, 'member': 'ImageData', 'value': base64.b64encode(data).decode('ascii')},
            {'ref': normal_ref, 'member': 'ImageImportPath', 'value': str(target)},
        ])
        result = {'imported_file': str(target), 'bytes': len(data), 'job': job, 'repair_origin': None}
        if not repair_origin:
            result['note'] = ('The native serializer drops PictureOrigin when saving a fresh import; compilation '
                              'will report "请从文件或者图库导入图片。" until the page XML carries '
                              '<PictureOrigin>File</PictureOrigin> after the ImageImportPath element. For automatic '
                              'repair, pass repair_origin=true on the initial import; populated controls reject reimport.')
            return result
        # 自动修补：先等待图片数据写入成功 -> 保存 -> 关闭 -> 修补页面 XML -> 重开
        self._wait_job(job)
        save_job = self.visible.request('save_project')
        self._wait_job(save_job)
        close_job = self.visible.request('close_project')
        self._wait_job(close_job)
        patched = []
        for wcfg in (project_dir / 'HMI' / 'Frame').rglob('*.wcfg'):
            text = wcfg.read_text(encoding='utf-8-sig')
            if str(target).replace('/', '\\') not in text.replace('/', '\\'):
                continue
            changed = 0
            out, cursor = [], 0
            for match in re.finditer(r'(<ImageImportPath>[^<]*</ImageImportPath>)(?!\s*<PictureOrigin>)', text):
                out.append(text[cursor:match.end()])
                out.append('<PictureOrigin>File</PictureOrigin>')
                cursor = match.end(); changed += 1
            if not changed:
                continue
            out.append(text[cursor:])
            wcfg.write_text(''.join(out), encoding='utf-8-sig')
            patched.append({'file': str(wcfg), 'inserted': changed})
        open_job = self.visible.request('open_project', file=str(Path(project_file).resolve()))
        self._wait_job(open_job, timeout=120)
        result['repair_origin'] = {'patched': patched}
        return result

    def _wait_job(self, job, timeout=60):
        if not isinstance(job, dict) or 'job_id' not in job:
            return job
        deadline = time.monotonic() + timeout
        delay = 0.02
        while True:
            # 快任务的首次应答已携带终态，直接消费，避免额外管道往返。
            state = job
            if state.get('status') == 'completed':
                return state.get('result')
            if state.get('status') == 'failed':
                raise RuntimeError(state.get('error') or 'native job failed')
            if time.monotonic() >= deadline:
                raise RuntimeError('native job still pending: ' + str(job.get('job_id')))
            job = self.visible.request('job', job_id=job['job_id'])
            if job.get('status') in ('completed', 'failed'):
                continue
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, 0.2)

    def build_start(self):
        state=self.visible.read('state')
        if not state.get('project'):raise RuntimeError('No active project; wait for native state before starting a build')
        return self.builds.start(state['project'])

    def build_status(self, build_id, wait_seconds=0):
        if wait_seconds and wait_seconds > 0:
            return self.builds.wait_status(build_id, wait_seconds=wait_seconds)
        return self.builds.status(build_id)

    def build_diagnostics(self):
        return self.visible.read('build_diagnostics')

    def canvas_configure_bit_switch(self, **args):
        return self.visible.request('drawing_configure_bit_switch', **args)

    def canvas_configure_window_switch(self, **args):
        return self.visible.request('drawing_configure_window_switch', **args)

    def canvas_configure_word_switch(self, **args):
        return self.visible.request('drawing_configure_word_switch', **args)

    def canvas_configure_switch_appearance(self, **args):
        return self.visible.request('drawing_configure_switch_appearance', **args)

    def page_set_background(self, **args):
        return self.visible.request('page_set_background', **args)

    def canvas_layout(self, **args):
        return self.visible.request('drawing_layout_graphics', **args)

    def canvas_duplicate(self, **args):
        return self.visible.request('drawing_duplicate_graphic', **args)

    def save_and_build(self, wait_seconds=30):
        """一键保存当前工程并隔离编译至终态，减少 save + build_start + build_status 往返。"""
        save_job = self.visible.request('save_project')
        saved = self._wait_job(save_job, timeout=60)
        project = saved.get('project') if isinstance(saved, dict) else None
        if not project:
            state = self.visible.read('state')
            project = state.get('project') if isinstance(state, dict) else None
        if not project:
            raise RuntimeError('No active project; cannot start build')
        started = self.builds.start(project)
        build_id = started['build_id']
        budget = 30.0 if wait_seconds is None else min(max(float(wait_seconds), 0.0), 60.0)
        if budget > 0:
            status = self.builds.wait_status(build_id, wait_seconds=budget)
        else:
            status = started
        result = dict(status)
        result['saved'] = True
        result['project'] = project
        return result

    def canvas_reorder(self, ref, action, page_uuid=None):
        args = {'ref': ref, 'action': action}
        if page_uuid is not None:
            args['page_uuid'] = page_uuid
        return self.visible.request('drawing_reorder_graphic', **args)

    def address_configure_modbus_tcp(self, ref, device_id, station, address, bit=None):
        """绑定直接地址到本工程已配置的网口 Modbus_TCP (PLCID 400) 从站 4X 寄存器。"""
        arguments = {'ref': ref, 'device_id': device_id, 'station': station, 'address': address}
        if bit is not None:
            arguments['bit'] = bit
        return self.visible.request('drawing_configure_modbus_tcp_address', **arguments)

    def page_configure_popup(self, **args):
        return self.visible.request('page_configure_popup', **args)

    def port_list(self):
        return self.visible.read('port_list')

    def port_configure_modbus_rtu(self, **args):
        return self.visible.request('port_configure_modbus_rtu', **args)

    def port_add_modbus_tcp(self, **args):
        return self.visible.request('port_add_modbus_tcp', **args)

    def port_remove_ethernet_plc(self, device_id):
        return self.visible.request('port_remove_ethernet_plc', device_id=device_id)

    def textlib_list(self):
        return self.visible.read('textlib_list')

    def textlib_add(self, name, statuses):
        return self.visible.request('textlib_add', name=name, statuses=statuses)

    def textlib_remove(self, id):
        return self.visible.request('textlib_remove', id=id)

    def label_list(self):
        return self.visible.read('label_list')

    def label_add(self, **args):
        return self.visible.request('label_add', **args)

    def label_remove(self, id):
        return self.visible.request('label_remove', id=id)

    def macro_list(self):
        return self.visible.read('macro_list')

    def macro_get(self, id_or_name):
        return self.visible.read('macro_get', id_or_name=id_or_name)

    def macro_add(self, **args):
        return self.visible.request('macro_add', **args)

    def macro_update(self, **args):
        return self.visible.request('macro_update', **args)

    def macro_remove(self, id_or_name):
        return self.visible.request('macro_remove', id_or_name=id_or_name)

    def alarm_list(self, **args):
        return self.visible.read('alarm_list', **args)

    def alarm_add(self, **args):
        return self.visible.request('alarm_add', **args)

    def alarm_remove(self, id):
        return self.visible.request('alarm_remove', id=id)

    def build_cancel(self, build_id):
        return self.builds.cancel(build_id)

    def pages_list(self):
        return self.visible.read('pages_list')

    def page_create(self, **args):
        return self.visible.request('page_create', **args)

    def page_open(self, uuid):
        return self.visible.request('page_open', uuid=uuid)

    def page_transmission_add(self, **args):
        return self.visible.request('page_transmission_add', **args)

    def sampling_add(self, **args):
        return self.visible.request('sampling_add', **args)

    def trend_bind_sampling(self, **args):
        return self.visible.request('drawing_configure_trend', **args)

    def disk_bind_sampling(self, **args):
        return self.visible.request('drawing_configure_trend', **args)

    def page_transmission_remove(self, ref):
        return self.visible.request('page_transmission_remove', ref=ref)

    def page_timer_add(self, **args):
        return self.visible.request('page_timer_add', **args)

    def page_timer_remove(self, ref):
        return self.visible.request('page_timer_remove', ref=ref)

    def page_rename(self, uuid, name):
        return self.visible.request('page_rename', uuid=uuid, name=name)

    def page_copy(self, uuid, name):
        return self.visible.request('page_copy', uuid=uuid, name=name)

    def page_delete(self, uuid):
        return self.visible.request('page_delete', uuid=uuid)

    def visible_commands(self, query=''):
        result = self.visible.read('commands')
        if 'commands' in result:
            result['commands'] = [c for c in result['commands'] if query.lower() in c['command'].lower()]
        return result

    def visible_open_project(self, project):
        """验证工程目录可被原生宿主打开，避免超长路径产生模态提示。"""
        folder = self.project(project)
        self.check_native_project_directory(folder)
        return self.visible.request('open_project',file=str(next(folder.glob('*.fsprj'))))

    def visible_run_command(self, command):
        raise RuntimeError('BACKGROUND_ONLY: Native command dispatch is disabled. Use dedicated background build, page, canvas and model APIs.')

    def visible_save(self):
        return self.visible.request('save_project')

    def visible_job(self, job_id, wait_seconds=0):
        if wait_seconds and wait_seconds > 0:
            return self.visible.wait_job(job_id, wait_seconds=wait_seconds)
        return self.visible.request('job', job_id=job_id)

    def clone_widget(self, project, page_id, source_file, widget_id, name):
        folder = self.project(project)
        with self.lock(folder):
            source = self.document_path(folder,source_file)
            if source.suffix.lower() != '.wcfg': raise ValueError('Source must be a page document')
            path = self.find_page(folder,page_id); before = path.read_bytes()
            stage = self.inside(path.with_suffix('.'+uuid.uuid4().hex+'.mcp-staging'))
            try:
                result = self.native.call('clone_widget',source=str(source),input=str(path),output=str(stage),widget_id=widget_id,name=name)
                if path.read_bytes() != before: raise RuntimeError('Page changed outside MCP; edit not committed')
                backups = self.inside(folder/'.mcp-backups'); backups.mkdir(exist_ok=True)
                backup = backups/(path.name+'.'+uuid.uuid4().hex); backup.write_bytes(before)
                os.replace(stage,path)
                result.update(file=str(path),backup=str(backup),native_roundtrip_verified=True)
                return result
            finally: stage.unlink(missing_ok=True)

    def type_schema(self, **args):
        return self.native.call('type_schema', **args)

    def document_path(self, folder, file):
        relative = Path(file)
        if relative.is_absolute() or any(x.startswith('.') for x in relative.parts):
            raise ValueError('Expected project-relative document path without hidden directories')
        path = self.inside(folder / relative)
        if not path.is_relative_to(folder) or path.suffix.lower() not in ('.cfg','.wcfg','.fsprj','.fsvg') or not path.is_file():
            raise ValueError('Unsupported project document')
        if path.stat().st_size > 8*1024*1024: raise ValueError('Document exceeds 8 MiB limit')
        return path

    def list_documents(self, project):
        folder = self.project(project); documents = []
        for candidate in sorted(folder.rglob('*')):
            relative = candidate.relative_to(folder)
            if any(x.startswith('.') for x in relative.parts) or candidate.suffix.lower() not in ('.cfg','.wcfg','.fsprj','.fsvg'): continue
            path = self.document_path(folder, str(relative))
            row = {'file':relative.as_posix(), 'bytes':path.stat().st_size}
            try: row.update(self.native.call('document', input=str(path)))
            except RuntimeError as e: row.update(native_deserialization_verified=False, reason=str(e))
            documents.append(row)
        return {'documents':documents}

    def read_document(self, project, file):
        path = self.document_path(self.project(project),file)
        result = self.native.call('document',input=str(path)); content = path.read_bytes()
        result.update(file=file,sha256=hashlib.sha256(content).hexdigest(),xml=content.decode('utf-8-sig'))
        return result

    @staticmethod
    def xml_leaf(root, path):
        current = root
        for part in path.split('/'):
            match = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_.-]*)(?:\[([1-9][0-9]*)\])?',part)
            if not match: raise ValueError('Invalid XML path segment: '+part)
            children = [e for e in current if e.tag.rsplit('}',1)[-1] == match[1]]
            if match[2]:
                index = int(match[2])-1
                if index >= len(children): raise ValueError('XML index outside existing siblings: '+path)
                current = children[index]
            else:
                if len(children) != 1: raise ValueError('XML path must identify one element: '+path)
                current = children[0]
        if len(current) or current.attrib: raise ValueError('Only existing plain leaf values may be patched')
        return current

    def patch_document(self, project, file, expected_sha256, changes):
        folder = self.project(project); path = self.document_path(folder,file)
        with self.lock(folder):
            before = path.read_bytes()
            if hashlib.sha256(before).hexdigest() != expected_sha256: raise ValueError('Stale document hash; reread before editing')
            # minidom preserves namespace declarations used inside xsi:type values.
            from xml.dom import minidom
            if b'<!DOCTYPE' in before.upper() or b'<!ENTITY' in before.upper(): raise ValueError('DTD/entity not supported')
            root = ET.fromstring(before); targets = set()
            dom = minidom.parseString(before)
            for change in changes:
                leaf = self.xml_leaf(root,change['path'])
                if id(leaf) in targets: raise ValueError('Duplicate target in patch')
                targets.add(id(leaf))
                node = dom.documentElement
                for part in change['path'].split('/'):
                    match = re.fullmatch(r'([A-Za-z_][A-Za-z0-9_.-]*)(?:\[([1-9][0-9]*)\])?',part)
                    children = [n for n in node.childNodes if n.nodeType == n.ELEMENT_NODE and n.localName == match[1]]
                    node = children[int(match[2] or '1')-1]
                while node.firstChild: node.removeChild(node.firstChild)
                node.appendChild(dom.createTextNode(change['value']))
            stage = self.inside(path.with_suffix('.'+uuid.uuid4().hex+'.mcp-staging'))
            output = self.inside(stage.with_suffix('.native-staging'))
            try:
                stage.write_bytes(dom.toxml(encoding='utf-8'))
                result = self.native.call('document',input=str(stage),output=str(output))
                restored = ET.parse(output).getroot()
                for change in changes:
                    if (self.xml_leaf(restored,change['path']).text or '') != change['value']:
                        raise ValueError('Native serialization normalized or rejected edited value: '+change['path'])
                if path.read_bytes() != before: raise RuntimeError('Document changed outside MCP; edit not committed')
                backups = self.inside(folder/'.mcp-backups'); backups.mkdir(exist_ok=True)
                backup = backups/(path.name+'.'+uuid.uuid4().hex); backup.write_bytes(before)
                # Keep untouched XML exactly as supplied; native serialization is the verification copy.
                os.replace(stage,path)
                result.update(file=file,backup=str(backup),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),edited_values_verified=True,compiler='not_run')
                return result
            finally:
                stage.unlink(missing_ok=True); output.unlink(missing_ok=True)

    def capabilities(self):
        """列出实现入口与限定版本的验证基线；元数据声明不代表原生运行通过。"""
        commands = []
        for file in sorted((self.bin.parent/'Addins').rglob('*.addin')):
            try: root = ET.parse(file).getroot()
            except ET.ParseError: continue
            for element in root.iter():
                attrs = element.attrib
                if any(k.lower() in ('command','class','commandid') for k in attrs):
                    commands.append({'manifest':str(file.relative_to(self.bin.parent)),'element':element.tag,'attributes':dict(attrs)})
        return {'mcp_tools':[t['name'] for t in TOOLS], 'native_types':self.catalog(limit=1)['total'],
                'installed_declarations':commands, 'declarations_status':'metadata_only_not_callable',
                'coverage':{'dto_read_and_leaf_patch':'implemented_native_roundtrip','convenience_widget_creation':['text','rectangle','numeric_display'],
                'convenience_widget_gui_compatibility':'not_verified_for_all_models',
                'native_widget_clone':'existing_same_project_widgets_excluding_groups',
                'native_model_access':'in_process_inspect_get_set_call_factory',
                'native_canvas_pipeline':'static_text_prepare_edit_commit_save_reopen_real_mcp_verified',
                'native_canvas_ui_behavior':'no_property_dialog_no_mouse_input_foreground_preserved',
                'native_project_creation':'host_HMIProjectCreator_F010_verified',
                'native_basic_pages':'F010_list_create_open_rename_copy_delete_host_verified',
                'native_model_batch_edit':'page_geometry_native_undo_redo_save_reopen_prevalidation_and_UI_guards_host_verified',
                'compile':'background_BuildAsync_F010_native_compiler_success_no_dialog_foreground_preserved_verified',
                'compile_cancel':'cancellation_and_owned_process_cleanup_verified',
                'simulation':'offline_preview_via_simulate_compiled_and_simulate_offline_with_capture_and_owned_close',
                'download':'native_command_discovery_only','hardware':'not_verified'},
                'validation_baseline':{'fstudio_version':'3.0.15685.0','model':'F010',
                'scope':'representative_configurations_not_all_modes_or_hardware_runtime',
                'drawing_tools_exercised':52,'drawing_tools_compile_passed':42,
                'native_compiler_rejected':['CameraTool','DataTransmissionTool','PipeTool','SliderTool','StopWatchTool','StreamingMediaTool','TimePieceTool','TimerTool'],
                'guarded_native_deserialization_failure':['WindowSelectorTool'],
                'not_passed':['WebCameraTool']},
                'execution_policy':{'default':'background_native_model_operations_visible_canvas_drawing',
                'visible_prefix':'compatibility_names_for_background_host',
                'legacy_native_commands':'disabled_BACKGROUND_ONLY_no_dispatch',
                'offline_edits':'close_target_project_before_modifying_files'}}

    def call(self, name, args):
        if name == 'fstudio_health':
            return dict(self.native.call('health'), workspace=str(self.workspace), supported_widget_kinds=['text','rectangle','numeric_display'])
        return getattr(self, name.removeprefix('fstudio_'))(**args)


TOOL_PROFILES = {
    'full': None,
    'canvas': frozenset("""
        session_overview visible_start visible_job visible_create_project visible_open_project
        visible_close_project visible_save list_models pages_list page_create page_open
        public_page_open page_set_background drawing_tools canvas_snapshot canvas_create_many
        canvas_layout canvas_duplicate canvas_reorder canvas_remove_many canvas_render
        model_get_many model_set_many model_apply_many save_and_build build_status build_cancel
        simulate_compiled simulator_capture simulator_close simulator_helper_close
    """.split()),
    'offline': frozenset("""
        health list_models create_project list_pages read_page add_page upsert_widgets
        validate_project catalog type_schema list_documents read_document patch_document clone_widget
    """.split()),
}


def _call_result(data, result_format):
    # 文本内容和结构化结果来自同一次编码。所有动态片段都由 JSON 编码器产生。
    encoded = _json(data)
    content = '{"content":[{"type":"text","text":' + _json(encoded) + '}],"isError":false'
    if result_format == 'both':
        content += ',"structuredContent":' + encoded
    return content + '}'


def serve(service, *, tool_profile='full', result_format='both'):
    profile = TOOL_PROFILES[tool_profile]
    available = BY_NAME if profile is None else {
        name: spec for name, spec in BY_NAME.items() if name.removeprefix('fstudio_') in profile
    }
    listing = None
    initialized = False; ready = False
    def send(obj):
        sys.stdout.write(_json(obj) + '\n')
        sys.stdout.flush()

    def send_result(request_id, encoded):
        sys.stdout.write('{"jsonrpc":"2.0","id":' + _json(request_id) + ',"result":' + encoded + '}\n')
        sys.stdout.flush()
    for raw in sys.stdin:
        request_id = None
        try:
            try: message = json.loads(raw, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
            except (json.JSONDecodeError, ValueError):
                send({'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'Parse error'}}); continue
            if not isinstance(message, dict) or message.get('jsonrpc') != '2.0' or not isinstance(message.get('method'), str):
                send({'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'Invalid request'}}); continue
            method = message['method']; request_id = message.get('id')
            if 'id' not in message:
                if method == 'notifications/initialized' and initialized: ready = True
                continue
            if type(request_id) not in (str, int):
                send({'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'Invalid request ID'}}); continue
            params = message.get('params', {})
            if not isinstance(params, dict): raise ValueError('params must be an object')
            if method == 'initialize':
                if initialized: raise ValueError('Already initialized')
                version = params.get('protocolVersion')
                if not isinstance(version, str): raise ValueError('protocolVersion required')
                initialized = True
                result = {'protocolVersion': version if version in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0],
                          'capabilities': {'tools': {'listChanged':False}},
                          'serverInfo': {'name':'fstudio-dll-mcp','version':API_VERSION},
                          'instructions':'开场先调 fstudio_session_overview 看清工程/页面/串口/网口设备/宿主状态；未启动时用 fstudio_visible_start(wait_seconds=15) 一次等就绪。指示灯与开关同用 SwitchTool（指示灯设 tool_properties.IsIndicator=true），批量可用 fstudio_canvas_create_many（单批最多 80 控件/30 预设，支持一键内联 switch_labels/colors/indicator、bit/window/word_switch、local/rtu/tcp 地址）。排查遮挡用 fstudio_canvas_reorder，批量对齐/等距/平移用 fstudio_canvas_layout，同页批量复制控件用 fstudio_canvas_duplicate，页面改底色用 fstudio_page_set_background，一次回读兼布局体检用 fstudio_canvas_snapshot(audit=true, audit_overlaps=true)。构建验证优先用 fstudio_save_and_build(wait_seconds=30) 一步保存并编译。若慢操作返回 job_id，用 fstudio_visible_job(job_id, wait_seconds=15) 续查。'}
                if tool_profile == 'offline':
                    result['instructions'] = '离线模式。先用 fstudio_health 和 fstudio_list_models 检查环境。修改工程文件前请关闭目标工程，完成后用 fstudio_validate_project 做结构检查。'
                elif tool_profile == 'canvas':
                    result['instructions'] = '当前仅启用常用绘图和构建工具。' + result['instructions']
            elif method == 'ping': result = {}
            elif not ready: raise ValueError('Initialize and send notifications/initialized first')
            elif method == 'tools/list':
                if listing is None:
                    listing = _json({'tools': list(available.values())})
                send_result(request_id, listing)
                continue
            elif method == 'tools/call':
                name = params.get('name'); args = params.get('arguments', {})
                if not isinstance(name, str) or name not in available: raise ValueError('Unknown tool')
                validate(args, available[name]['inputSchema'])
                try:
                    encoded = _call_result(service.call(name, args), result_format)
                except Exception as e:
                    result = {'content':[{'type':'text','text':str(e)}], 'isError':True}
                else:
                    send_result(request_id, encoded)
                    continue
            else:
                send({'jsonrpc':'2.0','id':request_id,'error':{'code':-32601,'message':'Method not found'}}); continue
            send({'jsonrpc':'2.0','id':request_id,'result':result})
        except ValueError as e: send({'jsonrpc':'2.0','id':request_id,'error':{'code':-32602,'message':str(e)}})
        except Exception as e:
            print(type(e).__name__+': '+str(e), file=sys.stderr)
            send({'jsonrpc':'2.0','id':request_id,'error':{'code':-32603,'message':'Internal error'}})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--workspace', type=Path, default=HERE/'projects')
    parser.add_argument('--fstudio-bin', type=Path, default=DEFAULT_BIN)
    parser.add_argument('--tool-profile', choices=TOOL_PROFILES, default='full',
                        help='Limit tools listed and callable for this session (default: full)')
    parser.add_argument('--result-format', choices=('both', 'text'), default='both',
                        help='Return text and structuredContent (default), or JSON text only')
    args = parser.parse_args()
    if hasattr(sys.stdin, 'reconfigure'): sys.stdin.reconfigure(encoding='utf-8')
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    service = FStudio(args.workspace, args.fstudio_bin)
    try: serve(service, tool_profile=args.tool_profile, result_format=args.result_format)
    finally:
        service.visible.close()
        service.native.close()


if __name__ == '__main__': main()
