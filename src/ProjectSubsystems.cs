using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Reflection;

namespace FStudioMcp {
 internal static partial class VisibleHost {
  /// <summary>从已安装的 PLC 驱动配置中解析 4X Word 保持寄存器的组合 RegisterId，不硬编码驱动内部表。</summary>
  static uint ResolveModbus4XRegister(object configuration, string label) {
   var width = Enum.Parse(Native("Flexem.Studio.Hmi.Device.Configuration.AddressWidthType"), "Word");
   object register = null;
   try { register = CallNative(configuration, "GetRegister", (uint)4, width); } catch { register = null; }
   if (register == null) {
    foreach (var r in (IEnumerable)Member(configuration, "Registers")) {
     if (Convert.ToString(Member(r, "Name")) == "4X" && Convert.ToString(Member(r, "AddressWidth")) == "Word") { register = r; break; }
    }
   }
   if (register == null || Convert.ToString(Member(register, "Name")) != "4X" || Convert.ToString(Member(register, "AddressWidth")) != "Word")
    throw new InvalidOperationException("Native " + label + " 4X Word register verification failed");
   var idProp = register.GetType().GetProperty("Id");
   uint combinedId = idProp != null ? Convert.ToUInt32(idProp.GetValue(register, null)) : Convert.ToUInt32(Member(register, "RegisterId"));
   if (combinedId == 0) throw new InvalidOperationException("Native " + label + " 4X register returned empty id");
   return combinedId;
  }

  /// <summary>解析当前工程中已启用的 Modbus RTU 串口主站或 Modbus TCP 网口 PLC。</summary>
  static void ResolveModbusDevice(Guid deviceId, string expectedKind, out string actualKind, out string label, out object plcConfig) {
   var hmi = Member(CurrentProject(), "HMIInfo");
   var ports = ((IEnumerable)Member(Member(hmi, "LocalConnectionInfo"), "Ports")).Cast<object>().Where(p => (Guid)Member(p, "DeviceId") == deviceId).ToArray();
   var eths = ((IEnumerable)Member(Member(hmi, "EthernetConnectionInfo"), "InternetPLCInfos")).Cast<object>().Where(e => (Guid)Member(e, "DeviceId") == deviceId).ToArray();
   if (ports.Length + eths.Length != 1)
    throw new ArgumentException("device_id must match exactly one device in the current project");
   var cfgSvc = Member(PageServices(), "DeviceConfigurationService");
   if (ports.Length == 1) {
    if (expectedKind == "modbus_tcp") throw new ArgumentException("device_id refers to a serial port; expected a Modbus_TCP device");
    var port = ports[0];
    if (!(bool)Member(port, "IsUsed") || Convert.ToInt32(Member(port, "PLCID")) != 4 || Convert.ToString(Member(port, "PLCName")) != "Modbus RTU" || Convert.ToString(Member(port, "Mode")) != "Master")
     throw new ArgumentException("The serial port must be enabled with Modbus RTU PLCID 4 in Master mode");
    if ((bool)Member(port, "UseAddressStation"))
     throw new ArgumentException("The RTU port must use fixed station numbers instead of an address-controlled station");
    plcConfig = CallNative(cfgSvc, "GetSerialPlcConfiguration", 4);
    var plcIface = Native("Flexem.Studio.Hmi.Device.Configuration.IPlcConfiguration");
    int serialId = plcConfig == null ? -1 : Convert.ToInt32(plcIface.GetProperty("Id").GetValue(plcConfig, null));
    if (plcConfig == null || serialId != 4)
     throw new InvalidOperationException("The current project has no matching native Modbus RTU configuration");
    actualKind = "modbus_rtu";
    label = Convert.ToString(Member(port, "PortName"));
    return;
   }
   if (expectedKind == "modbus_rtu") throw new ArgumentException("device_id refers to an Ethernet PLC; expected a Modbus RTU serial port");
   var eth = eths[0];
   var plcId = Member(eth, "PLCID");
   if (plcId == null || Convert.ToInt32(plcId) != 400)
    throw new ArgumentException("The Ethernet PLC must use Modbus_TCP (PLCID 400)");
   if ((bool)Member(eth, "UseAddressStation"))
    throw new ArgumentException("The Modbus TCP device must use fixed station numbers instead of an address-controlled station");
   plcConfig = CallNative(cfgSvc, "GetInternetPlcConfiguration", 400);
   var tcpIface = Native("Flexem.Studio.Hmi.Device.Configuration.IPlcConfiguration");
   int tcpId = plcConfig == null ? -1 : Convert.ToInt32(tcpIface.GetProperty("Id").GetValue(plcConfig, null));
   if (plcConfig == null || tcpId != 400)
    throw new InvalidOperationException("The current project has no matching native Modbus_TCP configuration");
   actualKind = "modbus_tcp";
   label = Convert.ToString(Member(eth, "DeviceAlias"));
  }

  /// <summary>配置旧版 AddressInfo 模型（用于地址标签库和报警触发条件），支持本地或 Modbus 4X 设备。</summary>
  static void ConfigureLegacyAddressInfo(object addrInfo, string addressType, uint mainAddress, string dataType, Guid? deviceId, uint? station, uint? bit) {
   if (addrInfo == null || addrInfo.GetType().FullName != "Flexem.Studio.Models.HMI.AddressInfo")
    throw new ArgumentException("Expected a native AddressInfo instance");
   bool isBit = addressType == "Bit";
   string dt = isBit ? "Bool" : (String.IsNullOrEmpty(dataType) ? "UInt16" : dataType);
   var dtEnum = Enum.Parse(Native("Flexem.Studio.Hmi.DataType"), dt);
   var devices = Member(PageServices(), "DeviceService");
   if (!deviceId.HasValue) {
    var proto = isBit
     ? PageStatic("Flexem.Studio.Hmi.Models.Address.AddressData", "CreateBit", devices)
     : PageStatic("Flexem.Studio.Hmi.Models.Address.AddressData", "CreateWord", devices, dtEnum, true);
    var raw = Member(proto, "Raw");
    NativeSet(addrInfo, "UseByteReference", false);
    NativeSet(addrInfo, "AddressType", addressType);
    NativeSet(addrInfo, "DeviceId", Member(raw, "DeviceId"));
    NativeSet(addrInfo, "RegisterId", Member(Member(raw, "RegisterId"), "Id"));
    NativeSet(addrInfo, "MainAddress", mainAddress);
    NativeSet(addrInfo, "StationNO", 0);
    NativeSet(addrInfo, "SubAddress", (uint)0);
    NativeSet(addrInfo, "DataType", dt);
   } else {
    if (!station.HasValue || station.Value < 1 || station.Value > 247)
     throw new ArgumentException("station must be an integer in 1..247 when device_id is set");
    if (mainAddress < 1 || mainAddress > 65536)
     throw new ArgumentException("Modbus 4X address must be an integer in 1..65536");
    if (isBit && (!bit.HasValue || bit.Value > 15))
     throw new ArgumentException("bit (0..15) is required for a Modbus 4X bit address");
    string actualKind, devLabel; object plcConfig;
    ResolveModbusDevice(deviceId.Value, null, out actualKind, out devLabel, out plcConfig);
    uint regId = ResolveModbus4XRegister(plcConfig, actualKind);
    NativeSet(addrInfo, "UseByteReference", isBit);
    NativeSet(addrInfo, "AddressType", addressType);
    NativeSet(addrInfo, "DeviceId", deviceId.Value);
    NativeSet(addrInfo, "RegisterId", regId);
    NativeSet(addrInfo, "MainAddress", mainAddress);
    NativeSet(addrInfo, "StationNO", (int)station.Value);
    NativeSet(addrInfo, "SubAddress", isBit ? bit.Value : (uint)0);
    NativeSet(addrInfo, "DataType", dt);
   }
   CallNative(addrInfo, "UpdateAbbreviation");
   CallNative(addrInfo, "UpdateDeviceAbbreviation");
   CallNative(addrInfo, "CheckRules");
   if (Member(addrInfo, "DeviceInfo") == null || Member(addrInfo, "RegInfo") == null)
    throw new InvalidOperationException("Native AddressInfo did not resolve DeviceInfo/RegInfo after configuration");
  }

  static void QueueBuildItem(string itemName) {
   try {
    var bqs = Native("Flexem.Studio.Hmi.Services.BuildQueueService");
    var enumType = Native("Flexem.Studio.Hmi.Services.BuildItemType");
    var itemEnum = Enum.Parse(enumType, itemName);
    bqs.GetMethod("AddBuildItem", BindingFlags.Public | BindingFlags.Static, null, new[] { enumType }, null).Invoke(null, new[] { itemEnum });
   } catch { /* 编译队列在独立进程或尚未启动时可由用户显式重编 */ }
  }

  /// <summary>安全保存基于 XmlFileModelBase 的全局/系统配置，失败时回滚内存与磁盘文件。</summary>
  static string SaveXmlConfigWithRollback(object config, Action mutate, Action rollbackModel) {
   string file = Path.GetFullPath(Convert.ToString(Member(config, "FileName")));
   Within(file);
   byte[] original = File.Exists(file) ? File.ReadAllBytes(file) : null;
   try {
    mutate();
    CallNative(config, "SaveToFile", file);
    return file;
   } catch (Exception error) {
    var failures = new List<Exception> { error };
    try {
     if (original != null) File.WriteAllBytes(file, original);
     else if (File.Exists(file)) File.Delete(file);
    } catch (Exception fileRollbackError) {
     failures.Add(fileRollbackError);
    }
    if (rollbackModel != null) {
     try {
      rollbackModel();
     } catch (Exception modelRollbackError) {
      failures.Add(modelRollbackError);
     }
    }
    if (failures.Count > 1) throw new AggregateException("Configuration save and rollback failed", failures);
    throw;
   }
  }

  static Dictionary<string, object> DescribeSerialPort(object p) {
   bool used = (bool)Member(p, "IsUsed");
   int plcId = Convert.ToInt32(Member(p, "PLCID"));
   string plcName = Convert.ToString(Member(p, "PLCName")) ?? "";
   string mode = Convert.ToString(Member(p, "Mode")) ?? "";
   return Obj(
    "port_name", Convert.ToString(Member(p, "PortName")),
    "port_id", Member(p, "PortID"),
    "device_id", ((Guid)Member(p, "DeviceId")).ToString(),
    "is_used", used,
    "plc_id", plcId,
    "plc_name", plcName,
    "mode", mode,
    "work_mode", Convert.ToString(Member(p, "WorkMode")),
    "baud", Member(p, "Baud"),
    "data_bits", Member(p, "DataBits"),
    "stop_bits", Member(p, "StopBits"),
    "parity", Convert.ToString(Member(p, "ParityType")),
    "default_station", Member(p, "DefaultStation"),
    "use_address_station", Member(p, "UseAddressStation"),
    "alias", Convert.ToString(Member(p, "DeviceAlias")) ?? "",
    "modbus_rtu_ready", used && plcId == 4 && plcName == "Modbus RTU" && mode == "Master" && !(bool)Member(p, "UseAddressStation")
   );
  }

  static Dictionary<string, object> DescribeInternetPlc(object e) {
   var plcIdObj = Member(e, "PLCID");
   int? plcId = plcIdObj == null ? (int?)null : Convert.ToInt32(plcIdObj);
   var ipInfo = Member(e, "IPAddressInputInfo");
   var portInfo = Member(e, "IPPort");
   string ip = ipInfo == null ? "" : Convert.ToString(Member(ipInfo, "Fixed")) ?? "";
   string tcpPort = portInfo == null ? "" : Convert.ToString(Member(portInfo, "Constant")) ?? "";
   return Obj(
    "device_id", ((Guid)Member(e, "DeviceId")).ToString(),
    "alias", Convert.ToString(Member(e, "DeviceAlias")) ?? "",
    "plc_id", plcId,
    "plc_name", Convert.ToString(Member(e, "PLCName")) ?? "",
    "ip", ip,
    "port", tcpPort,
    "default_station", Member(e, "DefaultStation"),
    "use_address_station", Member(e, "UseAddressStation"),
    "modbus_tcp_ready", plcId == 400 && !(bool)Member(e, "UseAddressStation") && !String.IsNullOrEmpty(ip)
   );
  }

  /// <summary>串口 Modbus RTU 主站与网口 Modbus TCP 通信配置管理。</summary>
  static object PortOperation(Dictionary<string, object> a) {
   RequireProject();
   string op = S(a, "op");
   var hmi = Member(CurrentProject(), "HMIInfo");
   var local = Member(hmi, "LocalConnectionInfo");
   var eth = Member(hmi, "EthernetConnectionInfo");
   var ports = ((IEnumerable)Member(local, "Ports")).Cast<object>().ToArray();
   var internetPlcs = Member(eth, "InternetPLCInfos");

   if (op == "port_list") {
    return Obj(
     "model", Convert.ToString(Member(hmi, "Name")),
     "local_device_id", ((Guid)Member(hmi, "DeviceId")).ToString(),
     "file", Path.GetFullPath(Convert.ToString(Member(hmi, "FileName"))),
     "serial_ports", ports.Select(DescribeSerialPort).ToArray(),
     "ethernet_plcs", ((IEnumerable)internetPlcs).Cast<object>().Select(DescribeInternetPlc).ToArray()
    );
   }

   if (op == "port_configure_modbus_rtu") {
    string portName = S(a, "port_name").Trim();
    var target = ports.FirstOrDefault(p => String.Equals(Convert.ToString(Member(p, "PortName")), portName, StringComparison.OrdinalIgnoreCase));
    if (target == null) throw new ArgumentException("Serial port not found: " + portName + " (available: " + String.Join(", ", ports.Select(p => Convert.ToString(Member(p, "PortName"))).ToArray()) + ")");
    bool enabled = !a.ContainsKey("enabled") || Convert.ToBoolean(a["enabled"]);
    int baud = a.ContainsKey("baud") ? Convert.ToInt32(BatchNumber(a["baud"], "baud", 1200, 187500, true)) : Convert.ToInt32(Member(target, "Baud"));
    if (!new[] { 1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 187500 }.Contains(baud))
     throw new ArgumentException("Unsupported baud rate: " + baud);
    int dataBits = a.ContainsKey("data_bits") ? Convert.ToInt32(BatchNumber(a["data_bits"], "data_bits", 7, 8, true)) : 8;
    int stopBits = a.ContainsKey("stop_bits") ? Convert.ToInt32(BatchNumber(a["stop_bits"], "stop_bits", 1, 2, true)) : 1;
    string parity = a.ContainsKey("parity") ? S(a, "parity") : "None";
    if (!new[] { "None", "Odd", "Even" }.Contains(parity)) throw new ArgumentException("parity must be None, Odd or Even");
    string workMode = a.ContainsKey("work_mode") ? S(a, "work_mode") : "RS485_2";
    if (!new[] { "RS232", "RS485_2", "RS485_4" }.Contains(workMode)) throw new ArgumentException("work_mode must be RS232, RS485_2 or RS485_4");
    int station = a.ContainsKey("default_station") ? Convert.ToInt32(BatchNumber(a["default_station"], "default_station", 1, 247, true)) : 1;
    string alias = a.ContainsKey("alias") ? S(a, "alias").Trim() : null;
    if (alias != null && alias.Contains("#")) throw new ArgumentException("alias must not contain '#'");

    var cfg = CallNative(Member(PageServices(), "DeviceConfigurationService"), "GetSerialPlcConfiguration", 4);
    if (cfg == null) throw new InvalidOperationException("Native Modbus RTU driver (PLCID=4) is unavailable");

    // 备份旧值以便保存失败时恢复
    bool prevUsed = (bool)Member(target, "IsUsed");
    int prevPlc = Convert.ToInt32(Member(target, "PLCID"));
    string prevName = Convert.ToString(Member(target, "PLCName"));
    object prevMode = Member(target, "Mode"), prevWork = Member(target, "WorkMode"), prevParity = Member(target, "ParityType");
    int prevBaud = Convert.ToInt32(Member(target, "Baud")), prevData = Convert.ToInt32(Member(target, "DataBits")), prevStop = Convert.ToInt32(Member(target, "StopBits")), prevStation = Convert.ToInt32(Member(target, "DefaultStation"));
    bool prevAddrStation = (bool)Member(target, "UseAddressStation");
    string prevAlias = Convert.ToString(Member(target, "DeviceAlias"));
    int prevBcast = Convert.ToInt32(Member(target, "BoradCastNO"));
    int prevRespTimeout = Convert.ToInt32(Member(target, "PLCResponceTimeout"));
    int prevProto1 = Convert.ToInt32(Member(target, "ProtocolTimeout1"));
    int prevProto2 = Convert.ToInt32(Member(target, "ProtocolTimeout2"));
    int prevMaxWord = Convert.ToInt32(Member(target, "PacketMaxWord"));
    int prevMaxBit = Convert.ToInt32(Member(target, "PacketMaxBit"));
    int prevWordsBroke = Convert.ToInt32(Member(target, "WordsBrokeInterval"));
    int prevBitsBroke = Convert.ToInt32(Member(target, "BitsBrokeInterval"));
    int prevCommInt = Convert.ToInt32(Member(target, "CommunicationInterval"));
    int prevRetry = Convert.ToInt32(Member(target, "RetryTimes"));
    int prevDblOrder = Convert.ToInt32(Member(target, "DoubleOrder"));
    int prevQwOrder = Convert.ToInt32(Member(target, "QWordOrder"));
    int prevBaseAddr = Convert.ToInt32(Member(target, "BaseAddressNo"));
    var hasBaseProp = target.GetType().GetProperty("HasBaseAddress");
    object prevHasBase = hasBaseProp == null ? null : hasBaseProp.GetValue(target, null);

    string file = SaveXmlConfigWithRollback(hmi, () => {
     NativeSet(target, "PLCID", 4);
     NativeSet(target, "PLCName", "Modbus RTU");
     NativeSet(target, "Mode", "Master");
     NativeSet(target, "WorkMode", workMode);
     NativeSet(target, "Baud", baud);
     NativeSet(target, "DataBits", dataBits);
     NativeSet(target, "StopBits", stopBits);
     NativeSet(target, "ParityType", parity);
     NativeSet(target, "DefaultStation", station);
     NativeSet(target, "UseAddressStation", false);
     if (alias != null) NativeSet(target, "DeviceAlias", alias);
     // 对齐官方 Link\Serial\Modbus\Modbus RTU.cfg (ID=4) 打包与超时参数，防止沿用旧驱动或 0 值导致运行期崩毁；若原口已是有效 RTU 配置则保留用户调优值。
     if (prevPlc != 4 || prevMaxWord <= 0 || prevMaxBit <= 0) {
      NativeSet(target, "BoradCastNO", 255);
      NativeSet(target, "PLCResponceTimeout", 300);
      NativeSet(target, "ProtocolTimeout1", 30);
      NativeSet(target, "ProtocolTimeout2", 0);
      NativeSet(target, "PacketMaxWord", 16);
      NativeSet(target, "PacketMaxBit", 64);
      NativeSet(target, "WordsBrokeInterval", 8);
      NativeSet(target, "BitsBrokeInterval", 32);
      NativeSet(target, "CommunicationInterval", 30);
      NativeSet(target, "RetryTimes", 10);
      NativeSet(target, "DoubleOrder", 7);
      NativeSet(target, "QWordOrder", 7);
      NativeSet(target, "BaseAddressNo", 1);
      if (hasBaseProp != null) NativeSet(target, "HasBaseAddress", true);
     }
     NativeSet(target, "IsUsed", enabled);
     CallNative(target, "CheckRules");
    }, () => {
     NativeSet(target, "IsUsed", prevUsed); NativeSet(target, "PLCID", prevPlc); NativeSet(target, "PLCName", prevName);
     NativeSet(target, "Mode", prevMode); NativeSet(target, "WorkMode", prevWork); NativeSet(target, "Baud", prevBaud);
     NativeSet(target, "DataBits", prevData); NativeSet(target, "StopBits", prevStop); NativeSet(target, "ParityType", prevParity);
     NativeSet(target, "DefaultStation", prevStation); NativeSet(target, "UseAddressStation", prevAddrStation); NativeSet(target, "DeviceAlias", prevAlias);
     NativeSet(target, "BoradCastNO", prevBcast); NativeSet(target, "PLCResponceTimeout", prevRespTimeout);
     NativeSet(target, "ProtocolTimeout1", prevProto1); NativeSet(target, "ProtocolTimeout2", prevProto2);
     NativeSet(target, "PacketMaxWord", prevMaxWord); NativeSet(target, "PacketMaxBit", prevMaxBit);
     NativeSet(target, "WordsBrokeInterval", prevWordsBroke); NativeSet(target, "BitsBrokeInterval", prevBitsBroke);
     NativeSet(target, "CommunicationInterval", prevCommInt); NativeSet(target, "RetryTimes", prevRetry);
     NativeSet(target, "DoubleOrder", prevDblOrder); NativeSet(target, "QWordOrder", prevQwOrder);
     NativeSet(target, "BaseAddressNo", prevBaseAddr);
     if (hasBaseProp != null) NativeSet(target, "HasBaseAddress", prevHasBase);
    });
    QueueBuildItem("ConnectInfo");
    return Obj("port", DescribeSerialPort(target), "file", file, "persistence", "saved_connect_info");
   }

   if (op == "port_add_modbus_tcp") {
    string ipText = S(a, "ip").Trim();
    IPAddress parsedIp;
    if (!IPAddress.TryParse(ipText, out parsedIp) || parsedIp.AddressFamily != AddressFamily.InterNetwork || parsedIp.ToString() != ipText)
     throw new ArgumentException("ip must be a valid dotted IPv4 address");
    int tcpPort = a.ContainsKey("port") ? Convert.ToInt32(BatchNumber(a["port"], "port", 1, 65535, true)) : 502;
    int station = a.ContainsKey("default_station") ? Convert.ToInt32(BatchNumber(a["default_station"], "default_station", 1, 247, true)) : 1;
    var existingAliases = new HashSet<string>(
     ((IEnumerable)internetPlcs).Cast<object>().Select(x => Convert.ToString(Member(x, "DeviceAlias")) ?? "")
     .Concat(ports.Where(p => (bool)Member(p, "IsUsed")).Select(p => Convert.ToString(Member(p, "DeviceAlias")) ?? ""))
     .Where(s => !String.IsNullOrWhiteSpace(s)), StringComparer.OrdinalIgnoreCase);
    string alias;
    if (a.ContainsKey("alias") && !String.IsNullOrWhiteSpace(S(a, "alias"))) {
     alias = S(a, "alias").Trim();
     if (alias.Contains("#") || alias.Any(Char.IsControl)) throw new ArgumentException("alias must not contain '#' or control characters");
     if (existingAliases.Contains(alias)) throw new ArgumentException("Device alias already exists: " + alias);
    } else {
     int idx = 1;
     while (existingAliases.Contains("ModbusTCP_" + idx)) idx++;
     alias = "ModbusTCP_" + idx;
    }

    var cfg = CallNative(Member(PageServices(), "DeviceConfigurationService"), "GetInternetPlcConfiguration", 400);
    if (cfg == null) throw new InvalidOperationException("Native Modbus_TCP driver (PLCID=400) is unavailable");

    var item = PageStatic("Flexem.Studio.HMIWizard.InternetPLCInfo", "CreateAsChild");
    NativeSet(item, "PLCID", 400);
    NativeSet(item, "PLCName", "Modbus_TCP");
    NativeSet(item, "DeviceAlias", alias);
    NativeSet(item, "DefaultStation", station);
    NativeSet(item, "BoradCastNO", 0);
    NativeSet(item, "UseAddressStation", false);
    var ipInfo = Member(item, "IPAddressInputInfo");
    NativeSet(ipInfo, "Fixed", ipText);
    NativeSet(ipInfo, "IsEnable", true);
    var portInfo = Member(item, "IPPort");
    NativeSet(portInfo, "Type", "Constant");
    NativeSet(portInfo, "Constant", tcpPort.ToString(CultureInfo.InvariantCulture));
    NativeSet(portInfo, "Enable", true);
    var adv = Member(item, "AdvanceSetting");
    if (adv != null) {
     // 对齐官方 Link\Ethernet\Modbus\Modbus_TCP.cfg (ID=400) 打包与超时参数，防止 0 拆包上限导致 FSGUI 栈溢出。
     NativeSet(adv, "PLCID", 400);
     NativeSet(adv, "PLCName", "Modbus_TCP");
     NativeSet(adv, "DefaultStation", station);
     NativeSet(adv, "BoradCastNO", 0);
     NativeSet(adv, "PLCResponceTimeout", 300);
     NativeSet(adv, "ProtocolTimeout1", 3);
     NativeSet(adv, "ProtocolTimeout2", 3);
     NativeSet(adv, "PacketMaxWord", 16);
     NativeSet(adv, "PacketMaxBit", 64);
     NativeSet(adv, "WordsBrokeInterval", 2);
     NativeSet(adv, "BitsBrokeInterval", 8);
     NativeSet(adv, "CommunicationInterval", 5);
     NativeSet(adv, "RetryTimes", 10);
     NativeSet(adv, "DoubleOrder", 7);
     NativeSet(adv, "QWordOrder", 7);
     NativeSet(adv, "MasterStationNo", 1);
     NativeSet(adv, "BaseAddressNo", 1);
     if (adv.GetType().GetProperty("HasBaseAddress") != null) NativeSet(adv, "HasBaseAddress", true);
    }
    CallNative(item, "RefreshDeviceAliases", hmi);
    CallNative(item, "CheckRules");

    string file = SaveXmlConfigWithRollback(hmi, () => {
     CallNative(internetPlcs, "Add", item);
    }, () => {
     if (((IEnumerable)internetPlcs).Cast<object>().Any(x => Object.ReferenceEquals(x, item))) CallNative(internetPlcs, "Remove", item);
    });
    QueueBuildItem("ConnectInfo");
    return Obj("ethernet_plc", DescribeInternetPlc(item), "file", file, "persistence", "saved_connect_info");
   }

   if (op == "port_remove_ethernet_plc") {
    Guid id;
    if (!Guid.TryParse(S(a, "device_id"), out id) || id == Guid.Empty) throw new ArgumentException("device_id must be a valid UUID");
    var existing = ((IEnumerable)internetPlcs).Cast<object>().FirstOrDefault(x => (Guid)Member(x, "DeviceId") == id);
    if (existing == null) throw new ArgumentException("Ethernet PLC not found: " + id);
    var removedDesc = DescribeInternetPlc(existing);
    string file = SaveXmlConfigWithRollback(hmi, () => {
     CallNative(internetPlcs, "Remove", existing);
    }, () => {
     if (!((IEnumerable)internetPlcs).Cast<object>().Any(x => Object.ReferenceEquals(x, existing))) CallNative(internetPlcs, "Add", existing);
    });
    QueueBuildItem("ConnectInfo");
    return Obj("removed", removedDesc, "remaining_count", ((IEnumerable)internetPlcs).Cast<object>().Count(), "file", file);
   }

   throw new ArgumentException("Unknown port operation: " + op);
  }

  static Dictionary<string, object> DescribeTextLibItem(object item) {
   var statuses = ((IEnumerable)Member(item, "TextStatusInfos")).Cast<object>().Select(s => Obj(
    "sn", Member(s, "SN"),
    "texts", ((IEnumerable)Member(s, "LanguageTextInfos")).Cast<object>().Select(lt => Obj(
     "language_sn", Member(lt, "LanguageSN"),
     "text", Convert.ToString(Member(lt, "LanguageText")) ?? ""
    )).ToArray()
   )).ToArray();
   return Obj(
    "id", ((Guid)Member(item, "Id")).ToString(),
    "name", Convert.ToString(Member(item, "Name")) ?? "",
    "status_count", Member(item, "StatusCount"),
    "statuses", statuses
   );
  }

  /// <summary>多语言文本库读写管理。</summary>
  static object TextLibOperation(Dictionary<string, object> a) {
   RequireProject();
   string op = S(a, "op");
   var textLib = Member(CurrentProject(), "TextLib");
   var items = Member(textLib, "TextItemInfos");

   if (op == "textlib_list") {
    return Obj(
     "count", ((IEnumerable)items).Cast<object>().Count(),
     "file", Path.GetFullPath(Convert.ToString(Member(textLib, "FileName"))),
     "items", ((IEnumerable)items).Cast<object>().Select(DescribeTextLibItem).ToArray()
    );
   }

   if (op == "textlib_add") {
    string name = BatchString(a, "name", 200).Trim();
    if (((IEnumerable)items).Cast<object>().Any(x => String.Equals(Convert.ToString(Member(x, "Name")), name, StringComparison.OrdinalIgnoreCase)))
     throw new ArgumentException("Text library item already exists: " + name);
    var rawStatuses = BatchArray(a, "statuses", 256, true);
    if (rawStatuses.Length == 0) throw new ArgumentException("statuses must contain 1..256 entries");

    var parsedStatuses = new List<Tuple<int, Dictionary<int, string>>>();
    var seenSn = new HashSet<int>();
    for (int i = 0; i < rawStatuses.Length; i++) {
     var raw = rawStatuses[i];
     if (raw is string) {
      int sn = i;
      while (!seenSn.Add(sn)) sn++;
      parsedStatuses.Add(Tuple.Create(sn, new Dictionary<int, string> { { 1, (string)raw } }));
     } else {
      var obj = raw as Dictionary<string, object>;
      if (obj == null) throw new ArgumentException("Each statuses entry must be a string or an object");
      int sn = obj.ContainsKey("sn") ? Convert.ToInt32(BatchNumber(obj["sn"], "statuses.sn", 0, 65535, true)) : i;
      if (!seenSn.Add(sn)) throw new ArgumentException("Duplicate status sn: " + sn);
      var langMap = new Dictionary<int, string>();
      if (obj.ContainsKey("texts")) {
       var textsDict = obj["texts"] as Dictionary<string, object>;
       if (textsDict == null || textsDict.Count == 0) throw new ArgumentException("statuses.texts must be a non-empty {language_sn: text} object");
       foreach (var kv in textsDict) {
        int lsn;
        if (!Int32.TryParse(kv.Key, NumberStyles.Integer, CultureInfo.InvariantCulture, out lsn) || lsn < 1 || lsn > 64)
         throw new ArgumentException("Invalid language SN key in texts: " + kv.Key);
        if (!(kv.Value is string)) throw new ArgumentException("Language text must be a string");
        langMap[lsn] = (string)kv.Value;
       }
      } else if (obj.ContainsKey("text") && obj["text"] is string) {
       langMap[1] = (string)obj["text"];
      } else {
       throw new ArgumentException("Each status object must provide 'text' or 'texts'");
      }
      parsedStatuses.Add(Tuple.Create(sn, langMap));
     }
    }

    object created = null;
    string file = SaveXmlConfigWithRollback(textLib, () => {
     created = CallNative(items, "AddNew");
     NativeSet(created, "Id", Guid.NewGuid());
     NativeSet(created, "Name", name);
     string pinyin = name;
     try {
      var helper = Native("Flexem.Helper.Chinese2PinyinHelper");
      pinyin = Convert.ToString(helper.GetMethod("GetPinyin", new[] { typeof(string) }).Invoke(null, new object[] { name })).Trim();
     } catch { /* 拼音助手未加载时退回原名 */ }
     NativeSet(created, "PinyinName", pinyin);
     NativeSet(created, "StatusCount", parsedStatuses.Count);
     var statusCol = Member(created, "TextStatusInfos");
     foreach (var st in parsedStatuses) {
      var stItem = CallNative(statusCol, "AddNew");
      NativeSet(stItem, "SN", st.Item1);
      var langCol = Member(stItem, "LanguageTextInfos");
      foreach (var kv in st.Item2.OrderBy(k => k.Key)) {
       var lt = CallNative(langCol, "AddNew");
       NativeSet(lt, "LanguageSN", kv.Key);
       NativeSet(lt, "LanguageText", kv.Value);
      }
     }
    }, () => {
     if (created != null && ((IEnumerable)items).Cast<object>().Any(x => Object.ReferenceEquals(x, created))) CallNative(items, "Remove", created);
    });
    return Obj("item", DescribeTextLibItem(created), "count_after", ((IEnumerable)items).Cast<object>().Count(), "file", file);
   }

   if (op == "textlib_remove") {
    Guid id;
    if (!Guid.TryParse(S(a, "id"), out id) || id == Guid.Empty) throw new ArgumentException("id must be a valid UUID");
    var existing = ((IEnumerable)items).Cast<object>().FirstOrDefault(x => (Guid)Member(x, "Id") == id);
    if (existing == null) throw new ArgumentException("Text library item not found: " + id);
    var desc = DescribeTextLibItem(existing);
    string file = SaveXmlConfigWithRollback(textLib, () => {
     CallNative(items, "Remove", existing);
    }, () => {
     if (!((IEnumerable)items).Cast<object>().Any(x => Object.ReferenceEquals(x, existing))) CallNative(items, "Add", existing);
    });
    return Obj("removed", desc, "remaining_count", ((IEnumerable)items).Cast<object>().Count(), "file", file);
   }

   throw new ArgumentException("Unknown textlib operation: " + op);
  }

  static Dictionary<string, object> DescribeAddressLabel(object item) {
   var addr = Member(item, "AddressInfo");
   return Obj(
    "id", ((Guid)Member(item, "Id")).ToString(),
    "name", Convert.ToString(Member(item, "Name")) ?? "",
    "description", Convert.ToString(Member(item, "Description")) ?? "",
    "group", Convert.ToString(Member(item, "GroupName")) ?? "",
    "access_right", Member(item, "AccessRight"),
    "address_type", addr == null ? null : Convert.ToString(Member(addr, "AddressType")),
    "device_id", addr == null ? null : ((Guid)Member(addr, "DeviceId")).ToString(),
    "register_id", addr == null ? null : Member(addr, "RegisterId"),
    "address", addr == null ? null : Member(addr, "MainAddress"),
    "sub_address", addr == null ? null : Member(addr, "SubAddress"),
    "station", addr == null ? null : Member(addr, "StationNO"),
    "data_type", addr == null ? null : Convert.ToString(Member(addr, "DataType")),
    "abbreviation", addr == null ? "" : Convert.ToString(Member(addr, "Abbreviation")) ?? ""
   );
  }

  /// <summary>符号地址标签库管理。</summary>
  static object LabelOperation(Dictionary<string, object> a) {
   RequireProject();
   string op = S(a, "op");
   var labelLib = Member(CurrentProject(), "AddressLabelLib");
   var labels = Member(labelLib, "AddressLabels");

   if (op == "label_list") {
    return Obj(
     "count", ((IEnumerable)labels).Cast<object>().Count(),
     "file", Path.GetFullPath(Convert.ToString(Member(labelLib, "FileName"))),
     "labels", ((IEnumerable)labels).Cast<object>().Select(DescribeAddressLabel).ToArray()
    );
   }

   if (op == "label_add") {
    string name = BatchString(a, "name", 128).Trim();
    if (((IEnumerable)labels).Cast<object>().Any(x => String.Equals(Convert.ToString(Member(x, "Name")), name, StringComparison.OrdinalIgnoreCase)))
     throw new ArgumentException("Address label already exists: " + name);
    string addrType = a.ContainsKey("address_type") ? S(a, "address_type") : "Word";
    if (addrType != "Bit" && addrType != "Word") throw new ArgumentException("address_type must be Bit or Word");
    uint mainAddress = Convert.ToUInt32(BatchNumber(a["address"], "address", 0, UInt32.MaxValue, true));
    string dataType = a.ContainsKey("data_type") && a["data_type"] != null ? S(a, "data_type") : null;
    Guid? devId = null;
    if (a.ContainsKey("device_id") && a["device_id"] != null && !String.IsNullOrWhiteSpace(Convert.ToString(a["device_id"]))) {
     Guid parsed;
     if (!Guid.TryParse(S(a, "device_id"), out parsed) || parsed == Guid.Empty) throw new ArgumentException("device_id must be a valid non-empty UUID");
     devId = parsed;
    }
    uint? station = a.ContainsKey("station") && a["station"] != null ? (uint?)Convert.ToUInt32(BatchNumber(a["station"], "station", 1, 247, true)) : null;
    uint? bit = a.ContainsKey("bit") && a["bit"] != null ? (uint?)Convert.ToUInt32(BatchNumber(a["bit"], "bit", 0, 15, true)) : null;
    string desc = a.ContainsKey("description") && a["description"] != null ? Convert.ToString(a["description"]) : "";
    string group = a.ContainsKey("group") && a["group"] != null ? Convert.ToString(a["group"]) : "";
    int accessRight = a.ContainsKey("access_right") && a["access_right"] != null ? Convert.ToInt32(BatchNumber(a["access_right"], "access_right", 0, 2, true)) : 0;

    object created = null;
    string file = SaveXmlConfigWithRollback(labelLib, () => {
     created = CallNative(labels, "AddNew");
     NativeSet(created, "Id", Guid.NewGuid());
     NativeSet(created, "Name", name);
     NativeSet(created, "Description", desc);
     NativeSet(created, "GroupName", group);
     NativeSet(created, "AccessRight", accessRight);
     ConfigureLegacyAddressInfo(Member(created, "AddressInfo"), addrType, mainAddress, dataType, devId, station, bit);
    }, () => {
     if (created != null && ((IEnumerable)labels).Cast<object>().Any(x => Object.ReferenceEquals(x, created))) CallNative(labels, "Remove", created);
    });
    return Obj("label", DescribeAddressLabel(created), "count_after", ((IEnumerable)labels).Cast<object>().Count(), "file", file);
   }

   if (op == "label_remove") {
    Guid id;
    if (!Guid.TryParse(S(a, "id"), out id) || id == Guid.Empty) throw new ArgumentException("id must be a valid UUID");
    var existing = ((IEnumerable)labels).Cast<object>().FirstOrDefault(x => (Guid)Member(x, "Id") == id);
    if (existing == null) throw new ArgumentException("Address label not found: " + id);
    var desc = DescribeAddressLabel(existing);
    string file = SaveXmlConfigWithRollback(labelLib, () => {
     CallNative(labels, "Remove", existing);
    }, () => {
     if (!((IEnumerable)labels).Cast<object>().Any(x => Object.ReferenceEquals(x, existing))) CallNative(labels, "Add", existing);
    });
    return Obj("removed", desc, "remaining_count", ((IEnumerable)labels).Cast<object>().Count(), "file", file);
   }

   throw new ArgumentException("Unknown label operation: " + op);
  }

  static Dictionary<string, object> DescribeMacro(object m, bool includeSource) {
   string src = Convert.ToString(Member(m, "SourceCode")) ?? "";
   var d = Obj(
    "id", ((Guid)Member(m, "UniqueId")).ToString(),
    "name", Convert.ToString(Member(m, "Name")) ?? "",
    "name_with_suffix", Convert.ToString(Member(m, "NameWithSuffix")) ?? "",
    "macro_type", Convert.ToString(Member(m, "MacroType")),
    "description", Convert.ToString(Member(m, "Description")) ?? "",
    "need_rebuild", Member(m, "NeedRebuild"),
    "line_count", src.Length == 0 ? 0 : src.Split('\n').Length,
    "file", Convert.ToString(Member(m, "FileName")) ?? ""
   );
   if (includeSource) d["source_code"] = src;
   return d;
  }

  static object FindMacro(object macroLib, string idOrName) {
   var macros = ((IEnumerable)Member(macroLib, "Macros")).Cast<object>().ToArray();
   Guid parsed;
   if (Guid.TryParse(idOrName, out parsed) && parsed != Guid.Empty) {
    var byId = macros.FirstOrDefault(m => (Guid)Member(m, "UniqueId") == parsed);
    if (byId != null) return byId;
   }
   var byName = macros.FirstOrDefault(m =>
    String.Equals(Convert.ToString(Member(m, "Name")), idOrName, StringComparison.OrdinalIgnoreCase) ||
    String.Equals(Convert.ToString(Member(m, "NameWithSuffix")), idOrName, StringComparison.OrdinalIgnoreCase));
   if (byName == null) throw new ArgumentException("Macro not found: " + idOrName);
   return byName;
  }

  /// <summary>C 宏脚本库读写管理（HMI\Macro\*.cfg）。</summary>
  static object MacroOperation(Dictionary<string, object> a) {
   RequireProject();
   string op = S(a, "op");
   var macroLib = Member(CurrentProject(), "MacroLib");
   var macros = Member(macroLib, "Macros");

   if (op == "macro_list") {
    var list = ((IEnumerable)macros).Cast<object>().Select(m => DescribeMacro(m, false)).ToArray();
    return Obj("count", list.Length, "macros", list);
   }

   if (op == "macro_get") {
    var target = FindMacro(macroLib, S(a, "id_or_name"));
    return Obj("macro", DescribeMacro(target, true));
   }

   if (op == "macro_add") {
    string rawName = BatchString(a, "name", 120).Trim();
    if (rawName.EndsWith(".c", StringComparison.OrdinalIgnoreCase)) rawName = rawName.Substring(0, rawName.Length - 2).Trim();
    if (rawName.Length == 0 || rawName.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
     throw new ArgumentException("Macro name contains invalid filename characters");
    if (((IEnumerable)macros).Cast<object>().Any(m => String.Equals(Convert.ToString(Member(m, "Name")), rawName, StringComparison.OrdinalIgnoreCase)))
     throw new ArgumentException("Macro already exists: " + rawName);
    string source = a.ContainsKey("source_code") && a["source_code"] is string ? (string)a["source_code"] : "";
    string macroType = a.ContainsKey("macro_type") && a["macro_type"] != null ? S(a, "macro_type") : "CommonMacro";
    if (macroType != "CommonMacro" && macroType != "SubMacro") throw new ArgumentException("macro_type must be CommonMacro or SubMacro");
    string desc = a.ContainsKey("description") && a["description"] != null ? Convert.ToString(a["description"]) : "";

    var info = PageStatic("Flexem.Studio.Macro.MacroInfo", "CreateAsChild");
    NativeSet(info, "Name", rawName);
    NativeSet(info, "NameWithSuffix", rawName + ".c");
    NativeSet(info, "Description", desc);
    NativeSet(info, "SourceCode", source);
    NativeSet(info, "NeedRebuild", true);
    NativeSet(info, "MacroType", macroType);
    NativeSet(info, "LastEditorType", "Normal");

    try {
     CallNative(macros, "Add", info);
     CallNative(macroLib, "Save");
    } catch {
     try { if (((IEnumerable)macros).Cast<object>().Any(m => Object.ReferenceEquals(m, info))) CallNative(macros, "Remove", info); } catch { }
     throw;
    }
    return Obj("macro", DescribeMacro(info, false), "count_after", ((IEnumerable)macros).Cast<object>().Count(), "persistence", "saved_macro_cfg");
   }

   if (op == "macro_update") {
    var target = FindMacro(macroLib, S(a, "id_or_name"));
    bool changed = false;
    string prevCode = Convert.ToString(Member(target, "SourceCode"));
    string prevDesc = Convert.ToString(Member(target, "Description"));
    bool prevRebuild = (bool)Member(target, "NeedRebuild");
    try {
     if (a.ContainsKey("source_code")) {
      if (!(a["source_code"] is string)) throw new ArgumentException("source_code must be a string");
      NativeSet(target, "SourceCode", (string)a["source_code"]);
      NativeSet(target, "NeedRebuild", true);
      changed = true;
     }
     if (a.ContainsKey("description")) {
      NativeSet(target, "Description", Convert.ToString(a["description"]) ?? "");
      changed = true;
     }
     if (!changed) throw new ArgumentException("Provide source_code or description to update");
     CallNative(macroLib, "Save");
    } catch {
     try { NativeSet(target, "SourceCode", prevCode); NativeSet(target, "Description", prevDesc); NativeSet(target, "NeedRebuild", prevRebuild); } catch { }
     throw;
    }
    return Obj("macro", DescribeMacro(target, false), "persistence", "saved_macro_cfg");
   }

   if (op == "macro_remove") {
    var target = FindMacro(macroLib, S(a, "id_or_name"));
    var desc = DescribeMacro(target, false);
    CallNative(macroLib, "DeleteMacroInfo", target);
    CallNative(macroLib, "Save");
    return Obj("removed", desc, "remaining_count", ((IEnumerable)macros).Cast<object>().Count());
   }

   throw new ArgumentException("Unknown macro operation: " + op);
  }

  static Dictionary<string, object> DescribeAlarmDetail(object info) {
   return Obj(
    "id", ((Guid)Member(info, "Id")).ToString(),
    "sn", Member(info, "SN"),
    "group_id", Member(info, "GroupId"),
    "urgency", Convert.ToString(Member(info, "UrgencyLevel")) ?? "",
    "text", Convert.ToString(Member(info, "LanguageTextA")) ?? "",
    "condition_type", Convert.ToString(Member(info, "FirstConditionAddressType")) ?? "",
    "data_type", Convert.ToString(Member(info, "FirstDataType")) ?? "",
    "condition_address", Convert.ToString(Member(info, "FirstConditionMainAddress")) ?? "",
    "condition_sub_address", Member(info, "FirstConditionSubAddress"),
    "condition_logic", Convert.ToString(Member(info, "FirstConditionLogic")) ?? "",
    "condition_value", Convert.ToString(Member(info, "FirstConditionA")) ?? "",
    "buzzer", Member(info, "IsBuzzer")
   );
  }

  /// <summary>报警与事件数据库（fs2.s3db）条目读写管理。</summary>
  static object AlarmOperation(Dictionary<string, object> a) {
   RequireProject();
   string op = S(a, "op");
   const string bllType = "Flexem.Studio.HMI.AlarmAndEventItems.AlarmAndEventDetailInfoBLL";

   if (op == "alarm_list") {
    int groupId = a.ContainsKey("group_id") ? Convert.ToInt32(BatchNumber(a["group_id"], "group_id", 0, Int32.MaxValue, true)) : 0;
    int page = a.ContainsKey("page") ? Convert.ToInt32(BatchNumber(a["page"], "page", 1, Int32.MaxValue, true)) : 1;
    int pageSize = a.ContainsKey("page_size") ? Convert.ToInt32(BatchNumber(a["page_size"], "page_size", 1, 100, true)) : 50;
    var rows = ((IEnumerable)PageStatic(bllType, "GetAlarmAndEventInfoByPageNum", page, pageSize, groupId)).Cast<object>().ToArray();
    int total = Convert.ToInt32(PageStatic(bllType, "GetTotalCountByGroupId", groupId));
    return Obj(
     "total_count", total,
     "group_id", groupId,
     "page", page,
     "page_size", pageSize,
     "alarms", rows.Select(DescribeAlarmDetail).ToArray()
    );
   }

   if (op == "alarm_add") {
    string text = BatchString(a, "text", 500).Trim();
    string addrType = a.ContainsKey("address_type") ? S(a, "address_type") : "Bit";
    if (addrType != "Bit" && addrType != "Word") throw new ArgumentException("address_type must be Bit or Word");
    uint address = Convert.ToUInt32(BatchNumber(a["address"], "address", 0, UInt32.MaxValue, true));
    int groupId = a.ContainsKey("group_id") ? Convert.ToInt32(BatchNumber(a["group_id"], "group_id", 1, Int32.MaxValue, true)) : 1;
    string urgency = a.ContainsKey("urgency") ? S(a, "urgency") : "NORMAL_LEVEL";
    if (!new[] { "HIGH_LEVEL", "NORMAL_LEVEL", "LOW_LEVEL" }.Contains(urgency))
     throw new ArgumentException("urgency must be HIGH_LEVEL, NORMAL_LEVEL or LOW_LEVEL");
    bool buzzer = a.ContainsKey("buzzer") && Convert.ToBoolean(a["buzzer"]);
    bool triggerOn = !a.ContainsKey("trigger_on") || Convert.ToBoolean(a["trigger_on"]);
    string comparator = a.ContainsKey("comparator") ? S(a, "comparator") : "Greater";
    if (!new[] { "Less", "Greater", "LessOrEqual", "GreaterOrEqual", "Equal", "NotEqual" }.Contains(comparator))
     throw new ArgumentException("comparator must be Less, Greater, LessOrEqual, GreaterOrEqual, Equal or NotEqual");
    double threshold = a.ContainsKey("threshold") ? BatchNumber(a["threshold"], "threshold", -1e12, 1e12, false) : 0.0;
    string dataType = a.ContainsKey("data_type") && a["data_type"] != null ? S(a, "data_type") : "UInt16";
    Guid? devId = null;
    if (a.ContainsKey("device_id") && a["device_id"] != null && !String.IsNullOrWhiteSpace(Convert.ToString(a["device_id"]))) {
     Guid parsed;
     if (!Guid.TryParse(S(a, "device_id"), out parsed) || parsed == Guid.Empty) throw new ArgumentException("device_id must be a valid non-empty UUID");
     devId = parsed;
    }
    uint? station = a.ContainsKey("station") && a["station"] != null ? (uint?)Convert.ToUInt32(BatchNumber(a["station"], "station", 1, 247, true)) : null;
    uint? bit = a.ContainsKey("bit") && a["bit"] != null ? (uint?)Convert.ToUInt32(BatchNumber(a["bit"], "bit", 0, 15, true)) : null;

    var item = PageStatic("Flexem.Studio.HMI.AlertAndEventItem", "CreateAsChild", groupId, false, false);
    Guid alarmId = Guid.NewGuid();
    int sn = Convert.ToInt32(PageStatic(bllType, "GetMaxSN")) + 1;
    NativeSet(item, "Id", alarmId);
    NativeSet(item, "SN", sn);
    NativeSet(item, "GroupSerialId", groupId);
    NativeSet(item, "UrgencyLevelType", urgency);
    NativeSet(item, "IsBuzzer", buzzer);
    NativeSet(item, "UsingType", "None"); // TextUsingType.None 表示使用自定义报警文本

    var labelCol = Member(item, "LableTextCollection");
    var setLang = new Action<int, string>((langSn, val) => {
     var existing = CallNative(labelCol, "GetItemByKey", langSn);
     if (existing != null) NativeSet(existing, "Value", val);
     else CallNative(labelCol, "AddDefault", langSn, val);
    });
    setLang(1, text);
    if (a.ContainsKey("texts") && a["texts"] != null) {
     var extra = a["texts"] as Dictionary<string, object>;
     if (extra == null) throw new ArgumentException("texts must be an object mapping language SN to string");
     foreach (var kv in extra) {
      int lsn;
      if (!Int32.TryParse(kv.Key, NumberStyles.Integer, CultureInfo.InvariantCulture, out lsn) || lsn < 1 || lsn > 64)
       throw new ArgumentException("Invalid language SN key in texts: " + kv.Key);
      if (!(kv.Value is string)) throw new ArgumentException("Alarm text must be a string");
      setLang(lsn, (string)kv.Value);
     }
    }

    var addrTypeEnum = Enum.Parse(Native("Flexem.Studio.Hmi.Address.AddressType"), addrType);
    var nullableAddrType = (object)addrTypeEnum;
    var condType = Native("Flexem.Studio.Models.HMI.GraphicsVisibilityConditionInfo");
    var createCond = condType.GetMethods(BindingFlags.Public | BindingFlags.Static).Single(m => m.Name == "CreateAsChild" && m.GetParameters().Length == 2);
    var cond = createCond.Invoke(null, new[] { nullableAddrType, (object)false });
    NativeSet(cond, "ConditionModel", addrType);
    if (addrType == "Bit") {
     NativeSet(cond, "IsConditionOn", triggerOn);
     ConfigureLegacyAddressInfo(Member(cond, "BitAddressInfo"), "Bit", address, "Bool", devId, station, bit);
    } else {
     NativeSet(cond, "ConditionType", "Range");
     var condVal = Member(cond, "ConditionValue");
     NativeSet(condVal, "ComparatorA", comparator);
     NativeSet(condVal, "RelationshipAB", "None");
     var aVal = Member(condVal, "AValue");
     NativeSet(aVal, "Type", "Constant");
     NativeSet(aVal, "Constant", threshold);
     ConfigureLegacyAddressInfo(Member(cond, "WordAddressInfo"), "Word", address, dataType, devId, station, null);
    }
    CallNative(Member(item, "TriggerConditionCollection"), "Add", cond);

    bool saved = (bool)PageStatic("Flexem.Studio.HMI.AlarmAndEventItems.AlarmAndEventUIItemHelper", "SaveAlarmAndEventItem", item, true);
    if (!saved) throw new InvalidOperationException("Native alarm save returned false");
    var persisted = PageStatic(bllType, "GetAlarmAndEventInfoById", alarmId);
    return Obj("alarm", DescribeAlarmDetail(persisted), "persistence", "saved_sqlite_alarm_db");
   }

   if (op == "alarm_remove") {
    Guid id;
    if (!Guid.TryParse(S(a, "id"), out id) || id == Guid.Empty) throw new ArgumentException("id must be a valid UUID");
    var found = PageStatic(bllType, "GetAlarmAndEventInfoById", id);
    if (found == null || (Guid)Member(found, "Id") != id) throw new ArgumentException("Alarm not found: " + id);
    var desc = DescribeAlarmDetail(found);
    bool deleted = (bool)PageStatic(bllType, "DeleteAlarmAndEventInfoById", id);
    if (!deleted) throw new InvalidOperationException("Native alarm deletion returned false: " + id);
    QueueBuildItem("AlertAndEvent");
    var dal = Native("Flexem.Studio.DAL.AlarmAndEventInfoDAL");
    var cacheField = dal.GetField("AlarmAndEventDataCache", BindingFlags.Public | BindingFlags.Static);
    if (cacheField != null) cacheField.SetValue(null, null);
    return Obj("removed", desc, "remaining_count", PageStatic(bllType, "GetTotalCountByGroupId", 0));
   }

   throw new ArgumentException("Unknown alarm operation: " + op);
  }
 }
}
