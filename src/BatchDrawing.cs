using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using System.Reflection;
using System.Text.RegularExpressions;
using System.Windows;

namespace FStudioMcp {
 internal static partial class VisibleHost {
  /// <summary>批量请求经过验证后的声明。保留输入边界，实际边界始终由原生模型回读。</summary>
  sealed class BatchWidget {
   internal Dictionary<string,object> Input;
   internal string Name;
   internal Rect Requested;
   internal DrawingDraft Draft;
   internal object Item,Component,SettingsHandler;
   internal bool ToolSettingsOpen,SettingsOpen;
  }

  /// <summary>UUID 是并发切页时的前置条件，不会自动切页；写入接口另行限制业务页。</summary>
  static void RequireBatchPage(Dictionary<string,object>a,object page){
   if(a.ContainsKey("page_uuid")){
    Guid expected;
    if(!(a["page_uuid"] is string)||!Guid.TryParse((string)a["page_uuid"],out expected))throw new ArgumentException("page_uuid must be a UUID string");
    if(expected!=PageUuid(page))throw new InvalidOperationException("Active page does not match page_uuid; no canvas changes were made");
   }
  }

  /// <summary>拒绝布尔、数字字符串、无穷与分数索引，避免 Convert 默认取整使分页丢对象。</summary>
  static double BatchNumber(object value,string name,double minimum,double maximum,bool integer){
   if(value==null||value is bool||value is string||!Scalar(value.GetType()))throw new ArgumentException(name+" must be a number");
   double number=Convert.ToDouble(value,CultureInfo.InvariantCulture);
   if(Double.IsNaN(number)||Double.IsInfinity(number)||number<minimum||number>maximum||(integer&&number!=Math.Truncate(number)))throw new ArgumentException("Invalid "+name);
   return number;
  }
  static object[] BatchArray(Dictionary<string,object>a,string name,int maximum,bool required){
   object raw;
   if(!a.TryGetValue(name,out raw)){if(required)throw new ArgumentException(name+" is required");return new object[0];}
   var sequence=raw as IEnumerable;
   if(sequence==null||raw is string||raw is IDictionary)throw new ArgumentException(name+" must be an array");
   var values=sequence.Cast<object>().Take(maximum+1).ToArray();
   if(values.Length>maximum)throw new ArgumentException(name+" permits at most "+maximum+" entries");
   return values;
  }
  static Dictionary<string,object> BatchObject(object value,string name){
   var result=value as Dictionary<string,object>;
   if(result==null)throw new ArgumentException(name+" must be an object");
   return result;
  }
  static string BatchString(Dictionary<string,object>a,string name,int maximum){
   object value;
   if(!a.TryGetValue(name,out value)||!(value is string)||String.IsNullOrWhiteSpace((string)value)||((string)value).Length>maximum||((string)value).Any(Char.IsControl))throw new ArgumentException(name+" must be a nonempty string without control characters");
   return (string)value;
  }
  static Rect DrawingBounds(object model){
   var p=Member(model,"Position");
   return new Rect(Convert.ToDouble(Member(p,"X")),Convert.ToDouble(Member(p,"Y")),Convert.ToDouble(Member(p,"Width")),Convert.ToDouble(Member(p,"Height")));
  }
  static Dictionary<string,object> BoundsResult(Rect r){return Obj("x",r.X,"y",r.Y,"width",r.Width,"height",r.Height);}
  static void SetDrawingBounds(object model,Rect r){
   var p=Member(model,"Position");
   NativeSet(p,"X",r.X);NativeSet(p,"Y",r.Y);NativeSet(p,"Width",r.Width);NativeSet(p,"Height",r.Height);
  }
  static void SetDrawingName(object model,string name){
   NativeSet(model,"Comment",name);
   var setName=model.GetType().GetMethod("SetDisplayName",new[]{typeof(string)});
   if(setName!=null)setName.Invoke(model,new object[]{name});
  }

  static Dictionary<string,object> DrawingPageInfo(object page){
   return Obj("uuid",PageUuid(page).ToString(),"id",Member(page,"Id"),"name",Member(page,"Name"),"type",Convert.ToString(Member(page,"Type")),
    "width",Convert.ToDouble(Member(page,"Width")),"height",Convert.ToDouble(Member(page,"Height")));
  }
  static void CountDrawingName(Dictionary<string,int> counts,string name){
   int n;counts.TryGetValue(name,out n);counts[name]=n+1;
  }
  /// <summary>与未筛选快照共享页面与同名统计语义；只读名称，不读位置、不分配模型句柄。</summary>
  static Dictionary<string,object> DrawingSummary(object view,object page){
   var counts=new Dictionary<string,int>(StringComparer.Ordinal);int total=0;
   foreach(object model in (IEnumerable)Member(page,"Graphicses")){
    CountDrawingName(counts,Convert.ToString(Member(model,"Comment")));total++;
   }
   return Obj("page",DrawingPageInfo(page),"total_count",total,"duplicate_name_count",counts.Count(x=>x.Value>1),"dirty",Member(view,"IsDirty"));
  }
  struct SnapshotItem {
   internal object Model;
   internal string Name;
   internal int Index;
   internal Rect Bounds;
  }
  /// <summary>按画布原顺序检查，以连续分组的外包矩形跳过不相交的整段图元，保留前 50 对的顺序。</summary>
  static Dictionary<string,object>[] DrawingOverlaps(SnapshotItem[] all){
   const int blockSize=16;
   var blocks=new Rect[(all.Length+blockSize-1)/blockSize];
   for(int i=0;i<all.Length;i++){
    if(i%blockSize==0)blocks[i/blockSize]=Rect.Empty;
    var bounds=all[i].Bounds;
    // 原生模型可能尚未给某个坐标赋值；NaN 不能污染同组其他图元的外包矩形。
    if(bounds.Width>0&&bounds.Height>0&&!Double.IsNaN(bounds.X)&&!Double.IsNaN(bounds.Y))blocks[i/blockSize].Union(bounds);
   }
   var overlaps=new List<Dictionary<string,object>>();
   for(int i=0;i<all.Length&&overlaps.Count<50;i++){
    var a=all[i].Bounds;if(a.Width<=0||a.Height<=0)continue;
    for(int k=(i+1)/blockSize;k<blocks.Length&&overlaps.Count<50;k++){
     if(!a.IntersectsWith(blocks[k]))continue;
     int end=Math.Min(all.Length,(k+1)*blockSize);
     for(int j=Math.Max(i+1,k*blockSize);j<end&&overlaps.Count<50;j++){
      var b=all[j].Bounds;
      if(b.Width<=0||b.Height<=0||!a.IntersectsWith(b)||a.Contains(b)||b.Contains(a))continue;
      var inter=Rect.Intersect(a,b);
      if(!inter.IsEmpty&&inter.Width>0.5&&inter.Height>0.5){
       overlaps.Add(Obj("a",all[i].Name,"b",all[j].Name,"a_index",i,"b_index",j,"intersection",BoundsResult(inter)));
      }
     }
    }
   }
   return overlaps.ToArray();
  }
  /// <summary>一次遍历当前页顶层图元，返回紧凑几何快照；筛选身份按全集合判断，分页不隐藏同名冲突。</summary>
  /// <remarks>不合成公共页，不展开组。index 只是本次集合位置，不能代替 UUID 或触摸层级。</remarks>
  static object DrawingSnapshot(Dictionary<string,object>a,object view,object page){
   var watch=Stopwatch.StartNew();RequireBatchPage(a,page);
   int offset=a.ContainsKey("offset")?(int)BatchNumber(a["offset"],"offset",0,Int32.MaxValue,true):0;
   int limit=a.ContainsKey("limit")?(int)BatchNumber(a["limit"],"limit",1,100,true):100;
   string[] names=null;
   if(a.ContainsKey("names")){
    // 快照只读匹配已有 Comment；旧工程的空白、换行名称也应可定位，不套用新建控件命名限制。
    names=BatchArray(a,"names",100,true).Select(x=>{var name=x as string;if(String.IsNullOrEmpty(name)||name.Length>512)throw new ArgumentException("names entries must be nonempty strings of at most 512 characters");return name;}).ToArray();
    if(names.Length==0||names.Distinct(StringComparer.Ordinal).Count()!=names.Length)throw new ArgumentException("names must contain 1..100 distinct names");
   }
   string namePrefix=null;
   if(a.ContainsKey("name_prefix")){
    namePrefix=a["name_prefix"] as string;
    if(String.IsNullOrEmpty(namePrefix)||namePrefix.Length>512)throw new ArgumentException("name_prefix must be a nonempty string of at most 512 characters");
   }
   HashSet<string> typeFilter=null;
   if(a.ContainsKey("types")){
    var rawTypes=BatchArray(a,"types",20,true).Select(x=>{var s=x as string;if(String.IsNullOrWhiteSpace(s)||s.Length>256)throw new ArgumentException("types entries must be nonempty strings");return s;}).ToArray();
    if(rawTypes.Length==0||rawTypes.Distinct(StringComparer.Ordinal).Count()!=rawTypes.Length)throw new ArgumentException("types must contain 1..20 distinct type names");
    typeFilter=new HashSet<string>(rawTypes,StringComparer.Ordinal);
   }
   string[] members=null;
   if(a.ContainsKey("members")){
    members=BatchArray(a,"members",10,true).Select(x=>{var s=x as string;if(String.IsNullOrWhiteSpace(s))throw new ArgumentException("members entries must be valid property paths");ModelMemberSegments(s);return s;}).ToArray();
    if(members.Length==0||members.Distinct(StringComparer.Ordinal).Count()!=members.Length)throw new ArgumentException("members must contain 1..10 distinct property paths");
   }
   bool doAudit=a.ContainsKey("audit")&&a["audit"] is bool&&(bool)a["audit"];
   bool auditOverlaps=a.ContainsKey("audit_overlaps")&&a["audit_overlaps"] is bool&&(bool)a["audit_overlaps"];
   if(auditOverlaps)doAudit=true;
   var wanted=names==null?null:new HashSet<string>(names,StringComparer.Ordinal);
   bool filtered=names!=null||namePrefix!=null||typeFilter!=null;
   var counts=new Dictionary<string,int>(StringComparer.Ordinal);
   var auditCounts=doAudit&&filtered?new Dictionary<string,int>(StringComparer.Ordinal):counts;
   var selected=new List<SnapshotItem>(limit);
   var auditItems=doAudit?new List<SnapshotItem>():null;
   int total=0,matched=0;
   foreach(object model in (IEnumerable)Member(page,"Graphicses")){
    var name=Convert.ToString(Member(model,"Comment"));
    var item=new SnapshotItem{Model=model,Name=name,Index=total++};
    // 体检覆盖全页；普通分页只为实际返回的条目读位置，仍扫描全部名称以识别跨页冲突。
    if(doAudit){
     item.Bounds=DrawingBounds(model);auditItems.Add(item);
     if(filtered)CountDrawingName(auditCounts,name);
    }
    if((wanted!=null&&!wanted.Contains(name))||(namePrefix!=null&&!name.StartsWith(namePrefix,StringComparison.Ordinal)))continue;
    if(typeFilter!=null&&!typeFilter.Contains(model.GetType().FullName)&&!typeFilter.Contains(model.GetType().Name))continue;
    CountDrawingName(counts,name);
    if(matched++<offset||selected.Count>=limit)continue;
    if(!doAudit)item.Bounds=DrawingBounds(model);
    selected.Add(item);
   }
   // 保持已发布接口的 {name,count} 结构；重复总数按全集合计算，列表最多返回 100 项。
   var duplicates=counts.Where(x=>x.Value>1).ToArray();
   var objects=selected.Select(x=>{
    var type=x.Model.GetType();
    var row=Obj("model",DescribeOwned(x.Model,view),"name",x.Name,"uuid",Convert.ToString(Member(x.Model,"UniqueId")),"type",type.FullName,"bounds",BoundsResult(x.Bounds),"index",x.Index);
    var zProp=type.GetProperty("ZIndex");
    if(zProp!=null&&zProp.GetGetMethod()!=null)row["z_index"]=zProp.GetValue(x.Model,null);
    if(members!=null){
     var projected=new Dictionary<string,object>();
     foreach(var path in members){
      try{projected[path]=DescribeOwned(ResolveMemberPath(x.Model,path),view);}
      catch(Exception ex){projected[path]=Obj("$error",ex.Message);}
     }
     row["properties"]=projected;
    }
    return row;
   }).ToArray();
   int consumed=offset+objects.Length;
   var pageInfo=DrawingPageInfo(page);
   var result=Obj("page_uuid",pageInfo["uuid"],"page",pageInfo,
    "items",objects,"total_count",total,"scope","active_page_top_level_only","matched_count",matched,"offset",offset,"limit",limit,"next_offset",consumed<matched?(object)consumed:null,"complete",consumed>=matched,
    "missing_names",names==null?new string[0]:names.Where(n=>!counts.ContainsKey(n)).ToArray(),"duplicate_names",duplicates.Take(100).Select(x=>Obj("name",x.Key,"count",x.Value)).ToArray(),"duplicate_name_count",duplicates.Length,
    "filtered",filtered,"includes_inherited",false,"expands_groups",false,"common_composition_included",false,"nested_children_included",false,"dirty",Member(view,"IsDirty"));
   if(doAudit){
    var all=auditItems.ToArray();
    double pageW=(double)pageInfo["width"],pageH=(double)pageInfo["height"];
    var oob=all.Where(x=>x.Bounds.Left<0||x.Bounds.Top<0||x.Bounds.Right>pageW||x.Bounds.Bottom>pageH).ToArray();
    var unnamed=all.Where(x=>String.IsNullOrWhiteSpace(x.Name)).Select(x=>x.Index).ToArray();
    var allDupCount=auditCounts.Count(x=>x.Value>1&&!String.IsNullOrWhiteSpace(x.Key));
    var overlaps=auditOverlaps?DrawingOverlaps(all):null;
    var auditObj=Obj("ok",oob.Length==0&&unnamed.Length==0&&allDupCount==0&&(!auditOverlaps||overlaps.Length==0),
     "out_of_bounds_count",oob.Length,"out_of_bounds",oob.Take(100).Select(x=>Obj("name",x.Name,"index",x.Index,"bounds",BoundsResult(x.Bounds))).ToArray(),
     "unnamed_count",unnamed.Length,"unnamed_indices",unnamed.Take(50).ToArray(),
     "duplicate_name_count",allDupCount);
    if(auditOverlaps){auditObj["overlap_count"]=overlaps.Length;auditObj["overlaps"]=overlaps;}
    result["audit"]=auditObj;
   }
   result["elapsed_ms"]=watch.Elapsed.TotalMilliseconds;
   return result;
  }

  /// <summary>整批先检查输入结构、工具类型、名称、数量和标量值；此阶段不创建模型、不登记组件。</summary>
  static List<BatchWidget> ValidateBatchSpecifications(Dictionary<string,object>a,object page){
   if(a.ContainsKey("presets"))throw new ArgumentException("Host expects expanded widgets; presets must be expanded by the MCP server");
   var inputs=BatchArray(a,"widgets",80,true);if(inputs.Length==0)throw new ArgumentException("widgets must contain 1..80 entries");
   var names=new HashSet<string>(((IEnumerable)Member(page,"Graphicses")).Cast<object>().Select(x=>Convert.ToString(Member(x,"Comment"))),StringComparer.Ordinal);
   var result=new List<BatchWidget>();int propertyCount=0;
   foreach(var raw in inputs){
    var spec=BatchObject(raw,"widget");
    var allowed=new[]{"name","tool","tool_properties","x","y","width","height","properties","local_addresses","modbus_rtu_addresses","modbus_tcp_addresses","numeric_zoom","numeric_limits","bit_switch","switch_action","window_switch","word_switch","switch_labels","switch_label_style","switch_colors","switch_indicator","text","text_style"};
    if(spec.Keys.Any(k=>!allowed.Contains(k)))throw new ArgumentException("Unknown widget field: "+spec.Keys.First(k=>!allowed.Contains(k)));
    string name=BatchString(spec,"name",200);
    if(!names.Add(name))throw new ArgumentException("Duplicate or existing widget name: "+name+"; creation is not upsert");
    string toolName=BatchString(spec,"tool",256);var type=Native(toolName);
    if(type.Namespace!="Flexem.Studio.GraphicsDesigner.Tools"||type.IsAbstract||type.ContainsGenericParameters||!type.Name.EndsWith("Tool")||type.GetConstructor(Type.EmptyTypes)==null)throw new ArgumentException("Expected a concrete native drawing tool: "+toolName);
    if(type.Name=="WindowSelectorTool"&&type.Assembly.GetName().Version.ToString()=="3.0.15685.0")throw new NotSupportedException("NATIVE_UNSUPPORTED: WindowSelectorTool cannot safely reopen in FStudio 3.0.15685.0");
    var coordinates=new double[4];var coordinateNames=new[]{"x","y","width","height"};
    for(int i=0;i<4;i++){
     object value;if(!spec.TryGetValue(coordinateNames[i],out value))throw new ArgumentException(coordinateNames[i]+" is required for "+name);
     coordinates[i]=BatchNumber(value,coordinateNames[i],i<2?0:1,16384,false);
    }
    if(spec.ContainsKey("tool_properties")){
     var properties=BatchObject(spec["tool_properties"],"tool_properties");if(properties.Count>20)throw new ArgumentException("At most 20 tool_properties are allowed");
     foreach(var pair in properties){
      var p=type.GetProperty(pair.Key,BindingFlags.Public|BindingFlags.Instance);
      if(p==null||p.GetSetMethod()==null||p.GetIndexParameters().Length!=0||!Scalar(p.PropertyType))throw new ArgumentException("Unsupported tool property: "+pair.Key);
      RequireBatchScalar(pair.Value,pair.Key);ConvertArg(pair.Value,p.PropertyType);
     }
    }
    var paths=new HashSet<string>(StringComparer.Ordinal);
    foreach(var entry in BatchArray(spec,"properties",60,false)){
     var change=BatchObject(entry,"property");string path=BatchString(change,"member",512);RequireBatchPath(path);
     if(change.Count!=2||!change.ContainsKey("value"))throw new ArgumentException("Each property requires only member and value");
     if(!paths.Add(path))throw new ArgumentException("Duplicate property path: "+path);
     RequireBatchScalar(change["value"],path);propertyCount++;
    }
    paths.Clear();
    foreach(var entry in BatchArray(spec,"local_addresses",8,false)){
     var address=BatchObject(entry,"local address");string path=BatchString(address,"member",512);RequireBatchPath(path);
     if(address.Count!=2||!address.ContainsKey("address"))throw new ArgumentException("Each local address requires only member and address");
     if(!paths.Add(path))throw new ArgumentException("Duplicate address path: "+path);
     BatchNumber(address["address"],"address",0,UInt32.MaxValue,true);
    }
    foreach(var entry in BatchArray(spec,"modbus_rtu_addresses",8,false)){
     var address=BatchObject(entry,"modbus_rtu_addresses");string path=BatchString(address,"member",512);RequireBatchPath(path);
     var rtuAllowed=new[]{"member","device_id","station","address","bit"};
     if(address.Keys.Any(k=>!rtuAllowed.Contains(k))||!address.ContainsKey("device_id")||!address.ContainsKey("station")||!address.ContainsKey("address"))throw new ArgumentException("Each modbus_rtu_addresses entry requires member, device_id, station and address");
     if(!paths.Add(path))throw new ArgumentException("Duplicate or conflicting address path: "+path);
     Guid devId;if(!(address["device_id"] is string)||!Guid.TryParse((string)address["device_id"],out devId)||devId==Guid.Empty)throw new ArgumentException("modbus_rtu_addresses.device_id must be a non-empty UUID");
     BatchNumber(address["station"],"station",1,247,true);
     BatchNumber(address["address"],"address",1,65536,true);
     if(address.ContainsKey("bit"))BatchNumber(address["bit"],"bit",0,15,true);
    }
    foreach(var entry in BatchArray(spec,"modbus_tcp_addresses",8,false)){
     var address=BatchObject(entry,"modbus_tcp_addresses");string path=BatchString(address,"member",512);RequireBatchPath(path);
     var tcpAllowed=new[]{"member","device_id","station","address","bit"};
     if(address.Keys.Any(k=>!tcpAllowed.Contains(k))||!address.ContainsKey("device_id")||!address.ContainsKey("station")||!address.ContainsKey("address"))throw new ArgumentException("Each modbus_tcp_addresses entry requires member, device_id, station and address");
     if(!paths.Add(path))throw new ArgumentException("Duplicate or conflicting address path: "+path);
     Guid devId;if(!(address["device_id"] is string)||!Guid.TryParse((string)address["device_id"],out devId)||devId==Guid.Empty)throw new ArgumentException("modbus_tcp_addresses.device_id must be a non-empty UUID");
     BatchNumber(address["station"],"station",1,247,true);
     BatchNumber(address["address"],"address",1,65536,true);
     if(address.ContainsKey("bit"))BatchNumber(address["bit"],"bit",0,15,true);
    }
    if(spec.ContainsKey("numeric_zoom")){
     if(type.Name!="NumericCharTool")throw new ArgumentException("numeric_zoom requires NumericCharTool");
     var zoom=BatchObject(spec["numeric_zoom"],"numeric_zoom");
     if(zoom.Count!=3||!zoom.ContainsKey("gain")||!zoom.ContainsKey("offset")||!zoom.ContainsKey("decimal_scaling"))throw new ArgumentException("numeric_zoom requires gain, offset and decimal_scaling");
     BatchNumber(zoom["gain"],"gain",-1e18,1e18,false);BatchNumber(zoom["offset"],"offset",-1e18,1e18,false);
     if(!(zoom["decimal_scaling"] is bool))throw new ArgumentException("numeric_zoom.decimal_scaling must be boolean");
    }
    if(spec.ContainsKey("numeric_limits")){
     if(type.Name!="NumericCharTool")throw new ArgumentException("numeric_limits requires NumericCharTool");
     var lim=BatchObject(spec["numeric_limits"],"numeric_limits");
     if(lim.Count!=3||!lim.ContainsKey("min")||!lim.ContainsKey("max")||!lim.ContainsKey("use_limit"))throw new ArgumentException("numeric_limits requires min, max and use_limit");
     double lo=BatchNumber(lim["min"],"min",-32768,65535,false),hi=BatchNumber(lim["max"],"max",-32768,65535,false);
     if(lo>hi)throw new ArgumentException("numeric_limits.min must not exceed max");
     if(!(lim["use_limit"] is bool)||!(bool)lim["use_limit"])throw new ArgumentException("numeric_limits.use_limit must be true");
    }
    int swCount=new[]{"bit_switch","switch_action","window_switch","word_switch"}.Count(spec.ContainsKey);
    if(swCount>1)throw new ArgumentException("Specify at most one of bit_switch, switch_action, window_switch or word_switch");
    if(spec.ContainsKey("bit_switch")){
     if(type.Name!="SwitchTool")throw new ArgumentException("bit_switch requires SwitchTool");
     var sw=BatchObject(spec["bit_switch"],"bit_switch");
     if(sw.Count!=2||!sw.ContainsKey("action")||!sw.ContainsKey("address"))throw new ArgumentException("bit_switch requires action and address");
     string act=BatchString(sw,"action",32);if(!new[]{"On","Off","Switch"}.Contains(act))throw new ArgumentException("bit_switch.action must be On, Off or Switch");
     BatchNumber(sw["address"],"address",0,UInt32.MaxValue,true);
    }
    if(spec.ContainsKey("switch_action")){
     if(type.Name!="SwitchTool")throw new ArgumentException("switch_action requires SwitchTool");
     var sw=BatchObject(spec["switch_action"],"switch_action");
     var swAllowed=new[]{"action_type","source_address","target_address"};
     if(sw.Keys.Any(k=>!swAllowed.Contains(k))||!sw.ContainsKey("action_type"))throw new ArgumentException("switch_action requires action_type");
     string act=BatchString(sw,"action_type",32);if(!new[]{"WindowOper","Word","DataTransfer","RecipeTransfer","Print"}.Contains(act))throw new ArgumentException("Unsupported switch_action.action_type: "+act);
     if(sw.ContainsKey("source_address"))BatchNumber(sw["source_address"],"source_address",0,UInt32.MaxValue,true);
     if(sw.ContainsKey("target_address"))BatchNumber(sw["target_address"],"target_address",0,UInt32.MaxValue,true);
    }
    if(spec.ContainsKey("window_switch")){
     if(type.Name!="SwitchTool")throw new ArgumentException("window_switch requires SwitchTool");
     var sw=BatchObject(spec["window_switch"],"window_switch");
     var wsAllowed=new[]{"oper_type","window_uuid","trigger","auto_popup_password"};
     if(sw.Keys.Any(k=>!wsAllowed.Contains(k))||!sw.ContainsKey("oper_type"))throw new ArgumentException("window_switch requires oper_type");
     string oper=BatchString(sw,"oper_type",32);
     if(!new[]{"Switch","Close","Popup","Return","ControlBar","BackHome","RevokeSwitch"}.Contains(oper))throw new ArgumentException("Unsupported window_switch.oper_type: "+oper);
     if(oper=="Switch"||oper=="Popup"){
      Guid wId;if(!sw.ContainsKey("window_uuid")||!(sw["window_uuid"] is string)||!Guid.TryParse((string)sw["window_uuid"],out wId)||wId==Guid.Empty)throw new ArgumentException("window_switch.window_uuid must be a non-empty UUID for "+oper);
     }else if(sw.ContainsKey("window_uuid")&&sw["window_uuid"]!=null){
      Guid wId;if(!(sw["window_uuid"] is string)||!Guid.TryParse((string)sw["window_uuid"],out wId)||wId==Guid.Empty)throw new ArgumentException("window_switch.window_uuid must be a valid UUID");
     }
     if(sw.ContainsKey("trigger")){string tr=BatchString(sw,"trigger",16);if(tr!="KeyDown"&&tr!="KeyUp")throw new ArgumentException("window_switch.trigger must be KeyDown or KeyUp");}
     if(sw.ContainsKey("auto_popup_password")&&!(sw["auto_popup_password"] is bool))throw new ArgumentException("window_switch.auto_popup_password must be boolean");
    }
    if(spec.ContainsKey("word_switch")){
     if(type.Name!="SwitchTool")throw new ArgumentException("word_switch requires SwitchTool");
     var sw=BatchObject(spec["word_switch"],"word_switch");
     var wdAllowed=new[]{"mode","address","value","min_value","max_value","loop","data_type","device_id","station","trigger"};
     if(sw.Keys.Any(k=>!wdAllowed.Contains(k))||!sw.ContainsKey("mode")||!sw.ContainsKey("address")||!sw.ContainsKey("value"))
      throw new ArgumentException("word_switch requires mode, address and value");
     string md=BatchString(sw,"mode",32);if(md!="Constant"&&md!="Add"&&md!="Subtract")throw new ArgumentException("word_switch.mode must be Constant, Add or Subtract");
     BatchNumber(sw["value"],"word_switch.value",-1e12,1e12,false);
     double? mn=sw.ContainsKey("min_value")&&sw["min_value"]!=null?(double?)BatchNumber(sw["min_value"],"word_switch.min_value",-1e12,1e12,false):null;
     double? mx=sw.ContainsKey("max_value")&&sw["max_value"]!=null?(double?)BatchNumber(sw["max_value"],"word_switch.max_value",-1e12,1e12,false):null;
     if(mn.HasValue&&mx.HasValue&&mn.Value>mx.Value)throw new ArgumentException("word_switch.min_value must not exceed max_value");
     if(sw.ContainsKey("device_id")&&sw["device_id"]!=null){
      Guid dId;if(!(sw["device_id"] is string)||!Guid.TryParse((string)sw["device_id"],out dId)||dId==Guid.Empty)throw new ArgumentException("word_switch.device_id must be a valid non-empty UUID");
      if(!sw.ContainsKey("station"))throw new ArgumentException("word_switch.station is required when device_id is set");
      BatchNumber(sw["station"],"word_switch.station",1,247,true);
      BatchNumber(sw["address"],"word_switch.address",1,65536,true);
     }else{
      BatchNumber(sw["address"],"word_switch.address",0,UInt32.MaxValue,true);
     }
     if(sw.ContainsKey("loop")&&sw["loop"]!=null){string lp=BatchString(sw,"loop",32);if(lp!="None"&&lp!="ForwardLoop"&&lp!="ReverseLoop")throw new ArgumentException("word_switch.loop must be None, ForwardLoop or ReverseLoop");}
     if(sw.ContainsKey("trigger")&&sw["trigger"]!=null){string tr=BatchString(sw,"trigger",16);if(tr!="KeyDown"&&tr!="KeyUp")throw new ArgumentException("word_switch.trigger must be KeyDown or KeyUp");}
    }
    if(spec.ContainsKey("switch_labels")||spec.ContainsKey("switch_label_style")||spec.ContainsKey("switch_colors")||spec.ContainsKey("switch_indicator")){
     if(type.Name!="SwitchTool")throw new ArgumentException("switch_labels/colors/indicator require SwitchTool");
     if(spec.ContainsKey("switch_labels")&&spec["switch_labels"]!=null){
      if(!(spec["switch_labels"] is string)){
       var arr=BatchArray(spec,"switch_labels",32,true);
       if(arr.Length==0)throw new ArgumentException("switch_labels must contain 1..32 strings");
       foreach(var item in arr)if(!(item is string)||((string)item).Length>512)throw new ArgumentException("Each switch_labels entry must be a string <= 512 chars");
      }
     }
     if(spec.ContainsKey("switch_label_style")&&spec["switch_label_style"]!=null){
      var st=BatchObject(spec["switch_label_style"],"switch_label_style");
      if(st.ContainsKey("font_size"))BatchNumber(st["font_size"],"switch_label_style.font_size",8,120,false);
      if(st.ContainsKey("color"))RequireArgbColor(st["color"],"switch_label_style.color");
      if(st.ContainsKey("bold")&&!(st["bold"] is bool))throw new ArgumentException("switch_label_style.bold must be boolean");
      if(st.ContainsKey("horizontal_alignment")&&!new[]{"Left","Center","Right"}.Contains(S(st,"horizontal_alignment")))throw new ArgumentException("Invalid switch_label_style.horizontal_alignment");
      if(st.ContainsKey("vertical_alignment")&&!new[]{"Top","Center","Bottom"}.Contains(S(st,"vertical_alignment")))throw new ArgumentException("Invalid switch_label_style.vertical_alignment");
     }
     if(spec.ContainsKey("switch_colors")&&spec["switch_colors"]!=null){
      var cols=BatchArray(spec,"switch_colors",32,true);
      if(cols.Length==0)throw new ArgumentException("switch_colors must contain 1..32 entries");
      foreach(var c in cols){
       if(c is string)RequireArgbColor(c,"switch_colors");
       else{
        var cd=BatchObject(c,"switch_colors");
        if(cd.ContainsKey("fill")&&cd["fill"]!=null)RequireArgbColor(cd["fill"],"switch_colors.fill");
        if(cd.ContainsKey("border")&&cd["border"]!=null)RequireArgbColor(cd["border"],"switch_colors.border");
        if((!cd.ContainsKey("fill")||cd["fill"]==null)&&(!cd.ContainsKey("border")||cd["border"]==null))throw new ArgumentException("Each switch_colors object requires fill and/or border");
       }
      }
     }
     if(spec.ContainsKey("switch_indicator")&&spec["switch_indicator"]!=null){
      var ind=BatchObject(spec["switch_indicator"],"switch_indicator");
      if(!ind.ContainsKey("address"))throw new ArgumentException("switch_indicator requires address");
      string md=ind.ContainsKey("mode")&&ind["mode"]!=null?S(ind,"mode"):"Bit";
      if(md!="Bit"&&md!="Word")throw new ArgumentException("switch_indicator.mode must be Bit or Word");
      if(ind.ContainsKey("device_id")&&ind["device_id"]!=null){
       Guid dv;if(!(ind["device_id"] is string)||!Guid.TryParse((string)ind["device_id"],out dv)||dv==Guid.Empty)throw new ArgumentException("switch_indicator.device_id must be a valid UUID");
       if(!ind.ContainsKey("station"))throw new ArgumentException("switch_indicator.station is required when device_id is set");
       BatchNumber(ind["station"],"switch_indicator.station",1,247,true);
       BatchNumber(ind["address"],"switch_indicator.address",1,65536,true);
       if(md=="Bit"){if(!ind.ContainsKey("bit"))throw new ArgumentException("switch_indicator.bit is required for Modbus Bit");BatchNumber(ind["bit"],"switch_indicator.bit",0,15,true);}
      }else BatchNumber(ind["address"],"switch_indicator.address",0,UInt32.MaxValue,true);
     }
    }
    // 原生标签编译规则不允许全部语言内容为空；声明式批量创建在任何模型修改前拒绝。
    if(type.Name=="StaticTextTool"&&(!spec.ContainsKey("text")||!(spec["text"] is string)||String.IsNullOrWhiteSpace((string)spec["text"])))throw new ArgumentException("StaticTextTool requires nonempty text; use canvas_prepare for staged configuration");
    if(spec.ContainsKey("text")||spec.ContainsKey("text_style")){
     if(type.Name!="StaticTextTool")throw new ArgumentException("text and text_style require StaticTextTool");
     if(spec.ContainsKey("text")&&(!(spec["text"] is string)||((string)spec["text"]).Length>4096))throw new ArgumentException("text must be a string of at most 4096 characters");
     if(spec.ContainsKey("text_style"))ValidateBatchTextStyle(BatchObject(spec["text_style"],"text_style"));
    }
    result.Add(new BatchWidget{Input=spec,Name=name,Requested=new Rect(coordinates[0],coordinates[1],coordinates[2],coordinates[3])});
   }
   if(propertyCount>3000)throw new ArgumentException("At most 3000 expanded properties are allowed per batch");
   return result;
  }
  static void RequireBatchScalar(object value,string name){
   if(value!=null&&!Scalar(value.GetType()))throw new ArgumentException("Batch property "+name+" requires a scalar value; shared model handles are not supported");
   if(value is double&&(Double.IsNaN((double)value)||Double.IsInfinity((double)value)))throw new ArgumentException("Non-finite value: "+name);
  }
  /// <summary>声明中禁止覆盖身份与几何，也不允许沿 Parent/服务路径修改其他对象。</summary>
  static void RequireBatchPath(string path){
   var segments=path.Split('.');
   if(segments.Length>16||segments.Any(s=>!Regex.IsMatch(s,"^[A-Za-z_][A-Za-z0-9_]*$")))throw new ArgumentException("Expected a plain property path: "+path);
   var forbidden=new[]{"Position","Comment","Name","DisplayName","ComponentId","UniqueId","Id","IsReferenced","Parent","Project","ProjectContext","Services","View","ViewModel"};
   if(segments.Any(s=>forbidden.Contains(s)))throw new ArgumentException("Identity, geometry and ownership paths cannot be set in batch properties: "+path);
  }
  static void ValidateBatchTextStyle(Dictionary<string,object>style){
   foreach(var pair in style){
    if(pair.Key=="font_size")BatchNumber(pair.Value,"font_size",8,120,false);
    else if(pair.Key=="color"){if(!(pair.Value is string)||!Regex.IsMatch((string)pair.Value,"^#[0-9A-Fa-f]{8}$"))throw new ArgumentException("color must be #AARRGGBB");}
    else if(pair.Key=="bold"){if(!(pair.Value is bool))throw new ArgumentException("bold must be boolean");}
    else if(pair.Key=="font_name")BatchString(style,"font_name",200);
    else throw new ArgumentException("Unsupported text_style field: "+pair.Key);
   }
  }

  /// <summary>为新控件补齐全部项目语言，并保持已发布批量接口对所有初始化语言应用文字和样式的行为。</summary>
  static void ConfigureBatchText(BatchWidget widget){
   if(widget.Draft.Tool.GetType().Name!="StaticTextTool")return;
   var normal=Member(widget.Draft.Model,"NormalInfo");var services=PageServices();
   int languageId=Convert.ToInt32(Member(Member(services,"LanguageService"),"CurrentLanguageId"));
   var languages=Member(Member(CurrentProject(),"HMIConfigInfo"),"LanguageConfigInfo");
   ConfigureBatchTextLanguages(normal,((IEnumerable)Member(languages,"LanguageInfos")).Cast<object>().ToArray(),languageId,widget.Input);
  }
  /// <summary>只配置本批新草稿；原生工厂复制各语言字体，不能复用项目字体对象或仅初始化当前语言。</summary>
  /// <remarks>保留原生已有条目并统一应用本次声明；当前语言仍决定画布预览，其他语言在切换时已有可编辑内容。</remarks>
  static void ConfigureBatchTextLanguages(object normal,object[] languages,int languageId,Dictionary<string,object> input){
   if(!languages.Any(x=>Convert.ToInt32(Member(x,"SN"))==languageId))throw new InvalidOperationException("Current native language is not configured");
   if((input.ContainsKey("text")||input.ContainsKey("text_style"))&&Convert.ToString(Member(normal,"UsingType"))!="Label")throw new ArgumentException("text and text_style cannot be combined with a non-Label static text mode");
   var contents=Member(normal,"StaticTextContentInfos");
   foreach(var language in languages){
    int configuredId=Convert.ToInt32(Member(language,"SN"));
    var content=((IEnumerable)contents).Cast<object>().SingleOrDefault(x=>Convert.ToInt32(Member(x,"LanguageSN"))==configuredId);
    if(content!=null)continue;
    // CreateAsChild 还有 IReadonlyFont 重载；精确匹配 FontInfo，原生实现经 DTO 创建独立字体数据。
    var nativeFont=Member(language,"FontInfo");
    if(nativeFont==null)throw new InvalidOperationException("Native language font is not initialized");
    var factory=Native("Flexem.Studio.Components.Graphicses.StaticTextContentInfo").GetMethod("CreateAsChild",new[]{typeof(int),nativeFont.GetType()});
    if(factory==null)throw new InvalidOperationException("Native language-font factory is unavailable");
    content=factory.Invoke(null,new[]{(object)configuredId,nativeFont});CallNative(contents,"Add",content);
   }
   NativeSet(normal,"LanguageSN",languageId);
   foreach(var content in ((IEnumerable)contents).Cast<object>()){
    NativeSet(content,"UsingType",Member(normal,"UsingType"));
    if(input.ContainsKey("text"))NativeSet(content,"LabelContent",input["text"]);
    if(input.ContainsKey("text_style")){
     var fontStyle=Member(content,"FontStyleInfo");var font=Member(fontStyle,"Font");
     if(font==null)throw new InvalidOperationException("Native text font is not initialized");
     // 与原批量接口一致：显式样式使用本条目的图形字体，防止已选样式或矢量字体覆盖声明。
     NativeSet(fontStyle,"UseFontStyle",false);NativeSet(font,"FontType","Graphic");
     var mapping=new Dictionary<string,string>{{"font_size","FontSize"},{"color","FontColor"},{"bold","IsBold"},{"font_name","FontName"}};
     foreach(var pair in (Dictionary<string,object>)input["text_style"])NativeSet(font,mapping[pair.Key],pair.Value);
    }
   }
  }

  /// <summary>GenerateId 扫描已登记对象而非递增计数；按类型预建 O(N) 编号表为同批草稿分配不冲突的编号。</summary>
  static void AllocateBatchComponentIds(List<BatchWidget>widgets,object context){
   var contract=Native("Flexem.Studio.GraphicsDesign.IGraphicsProvider");var provider=DesignerService(context,contract.FullName);
   var component=Native("Flexem.Studio.GraphicsDesign.IComponent");var updatable=Native("Flexem.Studio.GraphicsDesign.IUpdatableComponent");
   var idProp=component.GetProperty("ComponentId");var setMethod=updatable.GetMethod("SetComponentId");
   var usedByType=new Dictionary<Type,HashSet<int>>();
   foreach(var x in (IEnumerable)contract.GetProperty("Graphics").GetValue(provider,null)){
    if(component.IsInstanceOfType(x)){
     HashSet<int> set;var xt=x.GetType();
     if(!usedByType.TryGetValue(xt,out set)){set=new HashSet<int>();usedByType[xt]=set;}
     set.Add(Convert.ToInt32(idProp.GetValue(x,null)));
    }
   }
   foreach(var widget in widgets){
    var model=widget.Draft.Model;
    if(component.IsInstanceOfType(model)){
     var mt=model.GetType();
     HashSet<int> used;if(!usedByType.TryGetValue(mt,out used)){used=new HashSet<int>();usedByType[mt]=used;}
     int id=Convert.ToInt32(idProp.GetValue(model,null));
     int available=id;while(used.Contains(available)){if(available==Int32.MaxValue)throw new InvalidOperationException("No component id is available");available++;}
     if(available!=id){if(!updatable.IsInstanceOfType(model))throw new InvalidOperationException("Native model cannot allocate a distinct batch component id");setMethod.Invoke(model,new object[]{available});}
     used.Add(available);
    }
   }
  }

  /// <summary>仅对新草稿配置地址；复用既有原生设备/寄存器解析和直接地址限制。</summary>
  static void ConfigureBatchWidget(BatchWidget widget,object view){
   var draft=widget.Draft;var before=ToolHook(draft.Tool,"BeforeShowSetting",1);
   if(before!=null){widget.ToolSettingsOpen=true;before.Invoke(draft.Tool,new[]{draft.ViewModel});}
   // 新草稿尚未进入页面，可以按声明顺序设置；每步重新解析路径，跟随前一模式设置重建的子对象。
   // 后续属性失败会使整批草稿被丢弃，不会留下部分画布写入。
   foreach(var entry in BatchArray(widget.Input,"properties",60,false)){
    var change=(Dictionary<string,object>)entry;object target;var property=ResolvePropertyTarget(draft.Model,S(change,"member"),out target);
    RequireBackgroundModelTarget(target);
    if(!Scalar(property.PropertyType))throw new ArgumentException("Batch properties cannot replace native child objects: "+S(change,"member"));
    property.SetValue(target,ConvertArg(change["value"],property.PropertyType),null);
   }
   foreach(var entry in BatchArray(widget.Input,"local_addresses",8,false)){
    var address=(Dictionary<string,object>)entry;var target=ResolveMemberPath(draft.Model,S(address,"member"));
    var handle=(Dictionary<string,object>)DescribeOwned(target,draft);
    if(handle==null||!handle.ContainsKey("$ref"))throw new ArgumentException("Address path did not resolve to a native address: "+S(address,"member"));
    ConfigureLocalAddress(Obj("ref",S(handle,"$ref"),"address",address["address"]),view);
   }
   foreach(var entry in BatchArray(widget.Input,"modbus_rtu_addresses",8,false)){
    var address=(Dictionary<string,object>)entry;var target=ResolveMemberPath(draft.Model,S(address,"member"));
    var handle=(Dictionary<string,object>)DescribeOwned(target,draft);
    if(handle==null||!handle.ContainsKey("$ref"))throw new ArgumentException("Address path did not resolve to a native address: "+S(address,"member"));
    var rtuReq=Obj("ref",S(handle,"$ref"),"device_id",address["device_id"],"station",address["station"],"address",address["address"]);
    if(address.ContainsKey("bit"))rtuReq["bit"]=address["bit"];
    ConfigureModbusRtuAddress(rtuReq,view);
   }
   foreach(var entry in BatchArray(widget.Input,"modbus_tcp_addresses",8,false)){
    var address=(Dictionary<string,object>)entry;var target=ResolveMemberPath(draft.Model,S(address,"member"));
    var handle=(Dictionary<string,object>)DescribeOwned(target,draft);
    if(handle==null||!handle.ContainsKey("$ref"))throw new ArgumentException("Address path did not resolve to a native address: "+S(address,"member"));
    var tcpReq=Obj("ref",S(handle,"$ref"),"device_id",address["device_id"],"station",address["station"],"address",address["address"]);
    if(address.ContainsKey("bit"))tcpReq["bit"]=address["bit"];
    ConfigureModbusTcpAddress(tcpReq,view);
   }
   if(widget.Input.ContainsKey("numeric_zoom")){
    var zoom=(Dictionary<string,object>)widget.Input["numeric_zoom"];
    var modelHandle=(Dictionary<string,object>)DescribeOwned(draft.Model,draft);
    ConfigureNumericZoom(Obj("ref",S(modelHandle,"$ref"),"gain",zoom["gain"],"offset",zoom["offset"],"is_decimal_scaling",zoom["decimal_scaling"]),view);
   }
   if(widget.Input.ContainsKey("numeric_limits")){
    var lim=(Dictionary<string,object>)widget.Input["numeric_limits"];
    var modelHandle=(Dictionary<string,object>)DescribeOwned(draft.Model,draft);
    ConfigureNumericLimits(Obj("ref",S(modelHandle,"$ref"),"min",lim["min"],"max",lim["max"],"use_limit",lim["use_limit"]),view);
   }
   if(widget.Input.ContainsKey("bit_switch")){
    var sw=(Dictionary<string,object>)widget.Input["bit_switch"];
    var modelHandle=(Dictionary<string,object>)DescribeOwned(draft.Model,draft);
    ConfigureBitSwitch(Obj("ref",S(modelHandle,"$ref"),"action",sw["action"],"address",sw["address"]),view);
   }
   if(widget.Input.ContainsKey("switch_action")){
    var sw=(Dictionary<string,object>)widget.Input["switch_action"];
    ConfigureSwitchActionOnModel(sw,draft.Model,draft);
   }
   if(widget.Input.ContainsKey("window_switch")){
    var sw=(Dictionary<string,object>)widget.Input["window_switch"];
    ConfigureWindowSwitchOnModel(sw,draft.Model,draft);
   }
   if(widget.Input.ContainsKey("word_switch")){
    var sw=(Dictionary<string,object>)widget.Input["word_switch"];
    ConfigureWordSwitchOnModel(sw,draft.Model,draft);
   }
   if(widget.Input.ContainsKey("switch_labels")||widget.Input.ContainsKey("switch_label_style")||widget.Input.ContainsKey("switch_colors")||widget.Input.ContainsKey("switch_indicator")){
    var app=new Dictionary<string,object>();
    if(widget.Input.ContainsKey("switch_labels"))app["labels"]=widget.Input["switch_labels"];
    if(widget.Input.ContainsKey("switch_label_style"))app["label_style"]=widget.Input["switch_label_style"];
    if(widget.Input.ContainsKey("switch_colors"))app["colors"]=widget.Input["switch_colors"];
    if(widget.Input.ContainsKey("switch_indicator"))app["indicator"]=widget.Input["switch_indicator"];
    ConfigureSwitchAppearanceOnModel(app,draft.Model,draft,view);
   }
   ConfigureBatchText(widget);
   FinishBatchToolSettings(widget);
   SetDrawingName(draft.Model,widget.Name);SetDrawingBounds(draft.Model,widget.Requested);
  }
  static void FinishBatchToolSettings(BatchWidget widget){
   if(!widget.ToolSettingsOpen)return;
   widget.ToolSettingsOpen=false;
   var after=ToolHook(widget.Draft.Tool,"AfterShowSetting",1);if(after!=null)after.Invoke(widget.Draft.Tool,new[]{widget.Draft.ViewModel});
  }
  /// <summary>后台 Sliding 与原生鼠标绘图一样，必须在绑定器访问模板部件前应用模板。</summary>
  static void InitializeBatchView(object context,object component,Type viewType){
   if(viewType.FullName!="Flexem.Studio.GraphicsDesigner.Presentation.Shapes.Sliding")return;
   var element=(FrameworkElement)component;var canvas=Member(Member(context,"RootItem"),"View") as FrameworkElement;
   if(element.Style==null&&canvas!=null)element.Style=canvas.TryFindResource(viewType) as Style;
   element.ApplyTemplate();
   if(new[]{"BackgroundGalleryViewer","SliderGalleryViewer","Scale"}.Any(n=>Member(component,n)==null))throw new InvalidOperationException("Native Sliding view template did not initialize its required parts");
  }
  static bool BoundsDiffer(Rect a,Rect b){return Math.Abs(a.X-b.X)>0.01||Math.Abs(a.Y-b.Y)>0.01||Math.Abs(a.Width-b.Width)>0.01||Math.Abs(a.Height-b.Height)>0.01;}
  /// <summary>释放仅供批量内部地址设置使用的句柄，避免失败草稿或临时子模型长期保活。</summary>
  static void ForgetBatchDraft(DrawingDraft draft){
   ClearScopeHandles(draft);
  }

  /// <summary>按实例校验插入后的全集，保留新增模型的实际下标，避免逐个重复扫描画布。</summary>
  static Dictionary<object,int> CheckBatchInsertion(object[] original,object[] actual,object[] inserted){
   const string error="Native batch insertion changed unexpected canvas entries";
   if(actual.Length!=original.Length+inserted.Length)throw new InvalidOperationException(error);
   var positions=new Dictionary<object,int>(actual.Length,new ModelReferenceComparer());
   for(int i=0;i<actual.Length;i++){
    if(actual[i]==null||positions.ContainsKey(actual[i]))throw new InvalidOperationException(error);
    positions.Add(actual[i],i);
   }
   foreach(var model in original)if(!positions.Remove(model))throw new InvalidOperationException(error);
   if(!new HashSet<object>(inserted,positions.Comparer).SetEquals(positions.Keys))throw new InvalidOperationException(error);
   return positions;
  }
  /// <summary>整批草稿准备成功后以一次原生插入、一个撤销组提交；异常时逐项收集回滚失败，保留首错。</summary>
  static object DrawingCreateMany(Dictionary<string,object>a,object view,object page,object context){
   var watch=Stopwatch.StartNew();RequireBasicPage(page);RequireBatchPage(a,page);
   var widgets=ValidateBatchSpecifications(a,page);double validated=watch.Elapsed.TotalMilliseconds;
   var original=((IEnumerable)Member(page,"Graphicses")).Cast<object>().ToArray();
   object group=null,placement=null;bool placementCommitted=false,groupCommitted=false;
   var warnings=new List<string>();var results=new List<Dictionary<string,object>>();Dictionary<string,object> response=null;double prepared=0,inserted=0;
   try{
    // 不在撤销事务内创建默认模型，遵循原生 SingleStepCreateComponentTool 的初始化边界。
    foreach(var widget in widgets)widget.Draft=CreateDrawingDraft(widget.Input,page,context,true);
    AllocateBatchComponentIds(widgets,context);
    foreach(var widget in widgets)ConfigureBatchWidget(widget,view);
    // 原生工厂负责 UUID；在写入页面前验证其结果，禁止用空值或重复 UUID 作为稳定身份。
    var identities=new HashSet<Guid>(original.Select(x=>(Guid)Member(x,"UniqueId")));
    foreach(var widget in widgets){Guid uuid=(Guid)Member(widget.Draft.Model,"UniqueId");if(uuid==Guid.Empty||!identities.Add(uuid))throw new InvalidOperationException("Native factory returned an empty or duplicate widget UUID");}
    prepared=watch.Elapsed.TotalMilliseconds;
    var root=Member(context,"RootItem");group=CallNative(root,"OpenGroup","MCP: create "+widgets.Count+" widgets");
    var extensions=Member(Member(context,"Services"),"ExtensionManager");
    var componentService=DesignerService(context,"ICSharpCode.WpfDesign.IComponentService");
    var registry=DesignerService(context,"Flexem.Studio.GraphicsDesign.IRootGraphicRegistry");
    var settings=Native("Flexem.Studio.GraphicsDesign.IHandleSettings");
    var items=Array.CreateInstance(Native("ICSharpCode.WpfDesign.DesignItem"),widgets.Count);var bounds=new Rect[widgets.Count];
    for(int i=0;i<widgets.Count;i++){
     var widget=widgets[i];var viewType=(Type)Member(widget.Draft.Model,"ViewType");
     widget.Component=CallNative(extensions,"CreateInstanceWithCustomInstanceFactory",viewType,null);
     widget.Item=CallNative(componentService,"RegisterComponentForDesigner",widget.Component);items.SetValue(widget.Item,i);
     CallNative(extensions,"ApplyDefaultInitializers",widget.Item);InitializeBatchView(context,widget.Component,viewType);
     CallNative(registry,"RegisterRootGraphic",widget.Draft.Model,widget.Item);
     var element=Member(widget.Item,"View") as FrameworkElement;var handler=element==null?null:element.DataContext;
     if(handler!=null&&settings.IsInstanceOfType(handler)){
      widget.SettingsHandler=handler;widget.SettingsOpen=true;settings.GetMethod("BeforeSettings").Invoke(handler,new[]{widget.Item});
     }
     else if(widget.Input.ContainsKey("text")||widget.Input.ContainsKey("text_style"))throw new InvalidOperationException("Native static text settings handler is unavailable; text size was not verified");
     // 注册绑定可能先按默认字体修改尺寸；最终请求边界在刷新前再次施加。
     SetDrawingBounds(widget.Draft.Model,widget.Requested);
     if(widget.SettingsOpen){settings.GetMethod("AfterSettings").Invoke(widget.SettingsHandler,new[]{widget.Item,(object)true});widget.SettingsOpen=false;}
     bounds[i]=DrawingBounds(widget.Draft.Model);
    }
    var addItem=Native("ICSharpCode.WpfDesign.PlacementType").GetField("AddItem").GetValue(null);
    placement=Native("ICSharpCode.WpfDesign.PlacementOperation").GetMethod("TryStartInsertNewComponents").Invoke(null,new object[]{root,items,bounds,addItem});
    if(placement==null)throw new InvalidOperationException("Native designer rejected batch insertion");
    CallNative(placement,"Commit");placementCommitted=true;
    var actual=((IEnumerable)Member(page,"Graphicses")).Cast<object>().ToArray();
    var positions=CheckBatchInsertion(original,actual,widgets.Select(w=>w.Draft.Model).ToArray());
    foreach(var widget in widgets){
     var model=widget.Draft.Model;var actualBounds=DrawingBounds(model);bool adjusted=BoundsDiffer(widget.Requested,actualBounds);
     if(Convert.ToString(Member(model,"Comment"))!=widget.Name)throw new InvalidOperationException("Native widget name did not persist: "+widget.Name);
     if(adjusted)warnings.Add(widget.Name+"：原生文字或控件规则调整了请求尺寸，请检查相邻内容间距。");
     if(actualBounds.Left<0||actualBounds.Top<0||actualBounds.Right>Convert.ToDouble(Member(page,"Width"))||actualBounds.Bottom>Convert.ToDouble(Member(page,"Height")))warnings.Add(widget.Name+"：实际边界超出页面。");
     // 句柄与所有原生回读都在 commit 前完成；句柄上限等错误必须仍可触发整个批次回滚。
     results.Add(Obj("model",DescribeOwned(model,widget.Draft),"name",widget.Name,"uuid",Convert.ToString(Member(model,"UniqueId")),"type",model.GetType().FullName,"requested_bounds",BoundsResult(widget.Requested),"actual_bounds",BoundsResult(actualBounds),"bounds_adjusted",adjusted,"index",positions[model]));
    }
    inserted=watch.Elapsed.TotalMilliseconds;
    response=Obj("page_uuid",PageUuid(page).ToString(),"created",results.ToArray(),"count",results.Count,"warnings",warnings.ToArray(),"native_undo_transaction",true,"placement_operations",1,"canvas_changed",true,"dirty",Member(view,"IsDirty"),"persistence","save_project_to_persist","hardware_io",false,"text_scope","all_initialized_languages");
    CallNative(group,"Commit");groupCommitted=true;
    // 只转移已经存在的模型句柄；finally 会释放仍属草稿的临时地址句柄，不会误删结果。
    for(int i=0;i<widgets.Count;i++){
     widgets[i].Draft.CommittedView=view;
     refViews[S((Dictionary<string,object>)results[i]["model"],"$ref")]=view;
    }
    // IsDirty 可能在组提交事件后才更新。诊断读取失败不能把已成功的创建伪报为失败。
    try{response["dirty"]=Member(view,"IsDirty");}
    catch(Exception diagnostic){response["dirty"]=null;warnings.Add("创建已提交，但未能读取页面修改状态："+diagnostic.Message);response["warnings"]=warnings.ToArray();}
   }catch(Exception error){
    var failures=new List<Exception>{error};
    // placement 完成后再次 Abort 会掩盖原错；每个回滚步骤独立执行，外层组始终有机会恢复。
    if(placement!=null&&!placementCommitted)try{if(!(bool)Member(placement,"IsAborted")&&!(bool)Member(placement,"IsCommitted"))CallNative(placement,"Abort");}catch(Exception rollback){failures.Add(rollback);}
    foreach(var widget in widgets.Where(w=>w.SettingsOpen))try{Native("Flexem.Studio.GraphicsDesign.IHandleSettings").GetMethod("AfterSettings").Invoke(widget.SettingsHandler,new[]{widget.Item,(object)false});widget.SettingsOpen=false;}catch(Exception rollback){failures.Add(rollback);}
    if(group!=null&&!groupCommitted)try{CallNative(group,"Abort");}catch(Exception rollback){failures.Add(rollback);}
    foreach(var widget in widgets.Where(w=>w.Draft!=null)){
     try{FinishBatchToolSettings(widget);}catch(Exception cleanup){failures.Add(cleanup);}
     try{
      // 回滚不完整时保留仍挂在画布上的引用，避免把可诊断的残留对象进一步变成无效对象。
      bool attached=((IEnumerable)Member(page,"Graphicses")).Cast<object>().Any(x=>Object.ReferenceEquals(x,widget.Draft.Model));
      if(!attached&&(bool)Member(widget.Draft.Model,"IsReferenced"))CallNative(widget.Draft.Model,"DisableReference");
     }catch(Exception cleanup){failures.Add(cleanup);}
    }
    try{var after=((IEnumerable)Member(page,"Graphicses")).Cast<object>().ToArray();if(after.Length!=original.Length||after.Where((x,i)=>!Object.ReferenceEquals(x,original[i])).Any())failures.Add(new InvalidOperationException("Canvas rollback was incomplete; inspect the current page before retrying"));}catch(Exception verify){failures.Add(verify);}
    if(failures.Count>1)throw new AggregateException("Batch creation failed and rollback or cleanup was incomplete",failures);
    throw;
   }finally{foreach(var widget in widgets.Where(w=>w.Draft!=null))ForgetBatchDraft(widget.Draft);}
   response["elapsed_ms"]=watch.Elapsed.TotalMilliseconds;
   response["timings_ms"]=Obj("validation",validated,"draft_configuration",prepared-validated,"native_insertion",inserted-prepared,"commit_and_result",watch.Elapsed.TotalMilliseconds-inserted);
   return response;
  }
 }
}
