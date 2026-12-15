using System;
using System.Collections;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Interop;

namespace FStudioMcp {
 internal static partial class VisibleHost {
  [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr handle,int command);
  [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] static extern bool IsIconic(IntPtr handle);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr handle);
  /// <summary>显示已有工作台画布；后台启动尚未创建窗口句柄时，以不激活方式完成首次显示。</summary>
  static object ShowCanvasWithoutActivation() {
   RequireProject();
   var window=Application.Current.Windows.Cast<Window>().Single(w=>w.GetType().FullName=="ICSharpCode.SharpDevelop.Gui.WpfWorkbench");
   var before=GetForegroundWindow();var handle=new WindowInteropHelper(window).Handle;
   bool initialized=handle==IntPtr.Zero;
   if(initialized){
    // WPF 禁止在 WindowState.Maximized 且 ShowActivated=false 时首次调用 Show()；
    // 先以 Normal 状态非激活 Show() 初始化 HWND，再按原状态恢复 Maximized 并保持不抢焦点。
    bool activate=window.ShowActivated;
    var prevState=window.WindowState;
    try{
     window.ShowActivated=false;
     if(prevState==WindowState.Maximized)window.WindowState=WindowState.Normal;
     window.Show();
     handle=new WindowInteropHelper(window).Handle;
     if(prevState==WindowState.Maximized){window.WindowState=WindowState.Maximized;ShowWindow(handle,4);}
    }finally{window.ShowActivated=activate;}
   }
   if(handle==IntPtr.Zero)throw new InvalidOperationException("Native canvas window handle initialization failed");
   bool minimized=IsIconic(handle);
   // 已显示过的窗口用 SW_SHOWNOACTIVATE 恢复尺寸，保持当前应用焦点。
   if(minimized||window.WindowState==WindowState.Minimized||!IsWindowVisible(handle)){
    // WPF 的 WindowState 也必须复位；只调用 Win32 ShowWindow 会被绑定状态重新最小化。
    // 保持 ShowActivated=false，恢复画布时不抢占用户当前应用的键盘焦点。
    bool activate=window.ShowActivated;
    try{window.ShowActivated=false;window.WindowState=WindowState.Maximized;ShowWindow(handle,4);}
    finally{window.ShowActivated=activate;}
   }
   return Obj("visible",IsWindowVisible(handle),"minimized",IsIconic(handle),"was_minimized",minimized,"handle_initialized",initialized,"foreground_preserved",before==GetForegroundWindow(),"settings_operation_dispatched",false,"mouse_input_used",false);
  }
  sealed class DrawingDraft {public object Model, ViewModel, Tool, Page, CommittedView;}
  static readonly Dictionary<string,DrawingDraft> drawingDrafts=new Dictionary<string,DrawingDraft>();
  static readonly ConcurrentDictionary<string,MethodInfo> instanceMethodCache=new ConcurrentDictionary<string,MethodInfo>(StringComparer.Ordinal);
  static object CallNative(object target,string name,params object[] args){
   var targetType=target.GetType();
   bool cacheable=true;
   var parts=new string[args.Length+2];parts[0]=targetType.AssemblyQualifiedName;parts[1]=name;
   for(int i=0;i<args.Length;i++){
    if(args[i]==null){cacheable=false;break;}
    parts[i+2]=args[i].GetType().AssemblyQualifiedName;
   }
   MethodInfo chosen;
   if(cacheable){
    string key=String.Join("|",parts);
    if(instanceMethodCache.TryGetValue(key,out chosen))return chosen.Invoke(target,args);
    var methods=targetType.GetMethods(BindingFlags.Public|BindingFlags.Instance).Where(m=>m.Name==name&&!m.ContainsGenericParameters&&m.GetParameters().Length==args.Length&&m.GetParameters().Select((p,i)=>p.ParameterType.IsInstanceOfType(args[i])).All(x=>x)).ToArray();
    if(methods.Length!=1)throw new InvalidOperationException((methods.Length==0?"Missing":"Ambiguous")+" native call: "+targetType.FullName+"."+name);
    chosen=methods[0];instanceMethodCache[key]=chosen;return chosen.Invoke(target,args);
   }
   var dyn=targetType.GetMethods(BindingFlags.Public|BindingFlags.Instance).Where(m=>m.Name==name&&!m.ContainsGenericParameters&&m.GetParameters().Length==args.Length&&m.GetParameters().Select((p,i)=>args[i]==null||p.ParameterType.IsInstanceOfType(args[i])).All(x=>x)).ToArray();
   if(dyn.Length!=1)throw new InvalidOperationException((dyn.Length==0?"Missing":"Ambiguous")+" native call: "+targetType.FullName+"."+name);
   return dyn[0].Invoke(target,args);
  }
  static object DesignerView(){
   RequireProject();var view=Member(Resolve("Flexem.Studio.Workbench.IWorkbench"),"ActiveViewContent");
   if(view==null||view.GetType().FullName!="Flexem.Studio.HMI.Window.HMIWindowViewContent")throw new InvalidOperationException("An HMI page must be open in the designer");
   return view;
  }
  static object DesignerService(object context,string type){return CallNative(Member(context,"Services"),"GetService",Native(type));}
  static void NativeSet(object target,string property,object value){var p=ModelProperty(target.GetType(),property);if(p.GetSetMethod()==null)throw new ArgumentException("Native property is not publicly writable: "+property);p.SetValue(target,ConvertArg(value,p.PropertyType),null);}
  static MethodInfo ToolHook(object tool,string name,int count){return tool.GetType().GetMethods(BindingFlags.Instance|BindingFlags.Public|BindingFlags.NonPublic).SingleOrDefault(m=>m.Name==name&&m.GetParameters().Length==count);}
  /// <summary>补齐后台草稿的配方子模型；原生工具默认值省略这些数据，选定配方后会在保存时空引用。</summary>
  /// <param name="model">已关联当前项目、尚未加入画布的原生模型。</param>
  /// <exception cref="InvalidOperationException">项目未配置配方所需的显示语言。</exception>
  static void InitializeDrawingModel(object model){
   if(model.GetType().FullName!="Flexem.Studio.Components.Parts.RecipePart.RecipeDisplayInfo")return;
   var setting=Member(model,"RecipeSetting");
   var languages=Member(PageServices(),"LanguageConfigurationService");
   var first=((IEnumerable)Member(languages,"Configurations")).Cast<object>().FirstOrDefault();
   if(first==null)throw new InvalidOperationException("Recipe drawing requires a configured project language");
   // 配置项显式实现接口的 Id，不能按具体类型的公共属性读取。
   var languageContract=Native("Flexem.Studio.Hmi.Configurations.Language.IReadonlyLanguageConfigItem");
   int languageId=Convert.ToInt32(languageContract.GetProperty("Id").GetValue(first,null));
   int format=Convert.ToInt32(Member(setting,"DisplayFormat"));
   // 与原生属性编辑器采用相同的构造函数，仅初始化缺失字段，不覆盖已有配方配置。
   const string prefix="Flexem.Studio.Hmi.Models.Components.Parts.RecipePart.DataConfig.";
   if(Member(setting,"RecipeCommonSetting")==null)NativeSet(setting,"RecipeCommonSetting",Activator.CreateInstance(Native(prefix+"RecipeCommonSettingData"),new object[]{languageId,format}));
   if(Member(setting,"RecipeItemSettingList")==null)NativeSet(setting,"RecipeItemSettingList",Activator.CreateInstance(Native(prefix+"RecipeItemSettingDataList"),new object[]{languages,format}));
  }
  /// <summary>用原生工具创建完整草稿；静态文字批量通路直接初始化语言数据，避免无窗口的属性面板留下全局状态。</summary>
  static DrawingDraft CreateDrawingDraft(Dictionary<string,object>a,object page,object context,bool batch=false){
    var type=Native(S(a,"tool"));
    if(type.Namespace!="Flexem.Studio.GraphicsDesigner.Tools"||type.IsAbstract||type.ContainsGenericParameters||!type.Name.EndsWith("Tool"))throw new ArgumentException("Expected a concrete native drawing tool");
    // 此版本窗口选择器的 Child_Fetch 在载入 PagingAddress 前调用 OnFetching/Init，触发空引用。
    // 在创建草稿前拒绝，避免把无法再次打开的控件写入用户工程；未来版本不套用此限制。
    if(type.Name=="WindowSelectorTool"&&type.Assembly.GetName().Version.ToString()=="3.0.15685.0")
     throw new NotSupportedException("NATIVE_UNSUPPORTED: WindowSelectorTool in FStudio 3.0.15685.0 accesses PagingAddress before deserialization and prevents project reopening; draft creation was refused to preserve the project");
    var tool=Activator.CreateInstance(type);
    // 工具钩子需要当前设计上下文，但 Activate 会打开属性面板，因此只注入已有上下文。
    for(var baseType=type;baseType!=null;baseType=baseType.BaseType)foreach(var field in baseType.GetFields(BindingFlags.Instance|BindingFlags.NonPublic|BindingFlags.Public|BindingFlags.DeclaredOnly)){
     if(field.FieldType.FullName=="ICSharpCode.WpfDesign.DesignContext")field.SetValue(tool,context);
     if(field.FieldType.FullName=="ICSharpCode.WpfDesign.IDesignPanel")field.SetValue(tool,Member(Member(context,"Services"),"DesignPanel"));
    }
    if(a.ContainsKey("tool_properties"))foreach(var p in (Dictionary<string,object>)a["tool_properties"])NativeSet(tool,p.Key,p.Value);
    var create=ToolHook(tool,"CreateModel",0);if(create==null)throw new ArgumentException("Native tool has no model creation hook");
    var model=create.Invoke(tool,new object[0]);
    object vm;
    try{
     var project=Member(Resolve("Flexem.Studio.Hmi.Project.IHmiProjectService"),"CurrentProject");
     if(!(bool)Member(model,"IsReferenced"))CallNative(model,"EnableReference",project);
     InitializeDrawingModel(model);
     var createVm=ToolHook(tool,"CreateViewModel",1);
     // 基础几何模型自行初始化属性，无需调用属性面板工厂。
     bool basicShape=new[]{"LineTool","PolyLineTool","PolygonTool","RectangleTool","EllipseTool","ArcTool","SectorTool","SectorRingTool"}.Contains(tool.GetType().Name);
     // 批量文字在 ConfigureBatchText 中使用原生语言/字体工厂补全；省去面板视图模型的文本库扫描与事件订阅。
     vm=basicShape||(batch&&type.Name=="StaticTextTool")?null:createVm==null?Native("Flexem.Studio.GraphicsDesigner.PropertyViewModelFactory").GetMethod("GetViewModel",BindingFlags.Public|BindingFlags.Static).Invoke(null,new object[]{model}):createVm.Invoke(tool,new object[]{model});
     // SettingFirstCreateComponentTool 的默认 CreateViewModel 返回 null；原生 ShowSetting 此时回退到工厂。
     // 批量数值输入等工具的 BeforeShowSetting 依赖真正的属性视图模型；旧 prepare 不调用此钩子，保留其原有返回语义。
     if(batch&&vm==null&&!basicShape&&type.Name!="StaticTextTool")vm=Native("Flexem.Studio.GraphicsDesigner.PropertyViewModelFactory").GetMethod("GetViewModel",BindingFlags.Public|BindingFlags.Static).Invoke(null,new object[]{model});
    }catch(Exception error){
     // 草稿尚未登记，客户端无法显式丢弃；此处释放失败初始化建立的项目引用。
     try{if((bool)Member(model,"IsReferenced"))CallNative(model,"DisableReference");}
     catch(Exception cleanup){throw new AggregateException("Native draft initialization and reference cleanup failed",error,cleanup);}
     throw;
    }
   return new DrawingDraft{Model=model,ViewModel=vm,Tool=tool,Page=page};
  }
  /// <summary>仅在原生 CSLA 模型允许写入 DataType 时追加回写，避免位地址或锁定传输项触发 SecurityException。</summary>
  static void PreserveAddressDataType(List<Dictionary<string,object>>edits,string addressRef,string prefix,object raw,bool legacy,object dataType){
   if(legacy&&!(bool)Member(raw,"DataTypeIsEnabled"))return;
   edits.Add(Obj("ref",addressRef,"member",prefix+"DataType","value",dataType));
  }
  static object ConfigureLocalAddress(Dictionary<string,object>a,object view) {
   var address=Ref(a);string type=address.GetType().FullName;
   bool legacy=type=="Flexem.Studio.Models.HMI.AddressInfo";
   if(!legacy&&type!="Flexem.Studio.Hmi.Models.Address.AddressData")throw new ArgumentException("Expected an AddressInfo or AddressData handle");
   var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))throw new ArgumentException("Address must belong to the active page or its draft");
   object supplied=a["address"];
   if(supplied==null||supplied is bool||supplied is string)throw new ArgumentException("address must be an unsigned integer");
   double number=Convert.ToDouble(supplied);
   if(Double.IsNaN(number)||Double.IsInfinity(number)||number<0||number>UInt32.MaxValue||number!=Math.Truncate(number))throw new ArgumentException("address must be an unsigned integer");
   var raw=legacy?address:Member(address,"Raw");
   if(raw==null)throw new ArgumentException("Address Raw is not initialized");
   // 字内位是可转换的直接地址形式，不能与标签/索引/变量站号等高级引用混为一谈。
   // 后续使用本地 CreateBit/CreateWord 的原生默认值清理其标志，允许 RTU 字内位安全切回 LB。
   // 旧模型的配方设备通过 FormulaRegisterId 查找寄存器；标签设备也不能当作普通数字地址转换。
   // 仅检查启用标志，不清除休眠的配方/引用对象，避免更改与本次转换无关的配置。
   foreach(var target in new[]{address,raw}.Distinct())foreach(var flag in new[]{"IsLabelAddress","UseIndex","UseStationAddress","UseStationReference","UseTagByteReference","UseOffset","UseAddressReference","IsCombinedBits","IsVariableTagDevice","IsTagDevice","IsRecipeDevice","IsFormula"}){
    var property=target.GetType().GetProperty(flag);
    if(property!=null&&property.PropertyType==typeof(bool)&&(bool)property.GetValue(target,null))throw new ArgumentException("Configure local address requires a direct address; advanced option is active: "+flag);
   }
   string kind=Convert.ToString(Member(address,"AddressType"));
   if(kind!="Bit"&&kind!="Word")throw new ArgumentException("Unsupported native address type: "+kind);
   if(kind=="Word"&&(bool)Member(raw,legacy?"UseByteReference":"UseWordRegisterAsBit"))
    throw new ArgumentException("A Word address cannot be normalized from an active holding-register-bit mode");
   var devices=Member(PageServices(),"DeviceService");
   var source=kind=="Bit"?PageStatic("Flexem.Studio.Hmi.Models.Address.AddressData","CreateBit",devices):PageStatic("Flexem.Studio.Hmi.Models.Address.AddressData","CreateWord",devices,Member(raw,"DataType"),true);
   var sourceRaw=Member(source,"Raw");var register=Member(sourceRaw,"RegisterId");
   object dataType=Member(raw,"DataType");string id=S(a,"ref"),prefix=legacy?"":"Raw.";
   // 始终通过地址根路径写入：若某个 setter 替换 Raw，统一批量入口会检测到，而不是继续修改脱离的旧对象。
   // UseByteReference/UseWordRegisterAsBit 必须恢复为本地工厂的值，否则 LB 会继续被解释为 4X 字内位。
   var edits=new List<Dictionary<string,object>>{
    // 先切换字内位模式：旧模型的该属性规则会刷新寄存器，显式官方 RegisterId 必须随后写入以免被覆盖。
    Obj("ref",id,"member",prefix+(legacy?"UseByteReference":"UseWordRegisterAsBit"),"value",Member(sourceRaw,"UseWordRegisterAsBit")),
    Obj("ref",id,"member",prefix+"DeviceId","value",Member(sourceRaw,"DeviceId")),
    Obj("ref",id,"member",prefix+"RegisterId","value",legacy?Member(register,"Id"):register),
    Obj("ref",id,"member",prefix+"MainAddress","value",Convert.ToUInt32(number)),
    Obj("ref",id,"member",prefix+(legacy?"StationNO":"StationNo"),"value",Member(sourceRaw,"StationNo")),
    Obj("ref",id,"member",prefix+"SubAddress","value",Member(sourceRaw,"SubAddress")),
    Obj("ref",id,"member",prefix+"SubAddressIndex","value",Member(sourceRaw,"SubAddressIndex"))
   };
   PreserveAddressDataType(edits,id,prefix,raw,legacy,dataType);
   var changed=(Dictionary<string,object>)SetModelProperties(Obj("changes",edits.ToArray()));
   // 旧 AddressInfo 还保存派生缩写与规则结果；设备、寄存器及字内位模式改变后同步刷新。
   if(legacy){CallNative(address,"UpdateAbbreviation");CallNative(address,"UpdateDeviceAbbreviation");CallNative(address,"CheckRules");}
   // 回读必须重新解析当前子模型。写入前取得的 Raw 可能已被原生 setter 替换，不能用旧引用证明成功。
   raw=legacy?address:Member(address,"Raw");
   var actualRegister=Member(raw,"RegisterId");
   return Obj("model",DescribeOwned(address,scope),"address_type",kind,"device_id",Convert.ToString(Member(raw,"DeviceId")),"register_id",legacy?actualRegister:Member(actualRegister,"Id"),"address",Member(raw,"MainAddress"),"data_type",Convert.ToString(Member(raw,"DataType")),"native_undo_transaction",changed["native_undo_transaction"],"persistence","save_project_to_persist","hardware_io",false);
  }
  /// <summary>校验 RTU 工具的整数参数；拒绝布尔、字符串、小数和非有限数，避免宽松转换截断地址。</summary>
  static uint ModbusRtuInteger(Dictionary<string,object>a,string key,uint minimum,uint maximum){
   object supplied;if(!a.TryGetValue(key,out supplied)||supplied==null||supplied is bool||supplied is string)
    throw new ArgumentException(key+" must be an integer in "+minimum+".."+maximum);
   double number=Convert.ToDouble(supplied);
   if(Double.IsNaN(number)||Double.IsInfinity(number)||number!=Math.Truncate(number)||number<minimum||number>maximum)
    throw new ArgumentException(key+" must be an integer in "+minimum+".."+maximum);
   return Convert.ToUInt32(number);
  }
  /// <summary>
  /// 将当前页或未提交草稿中的直接地址绑定到已启用的 Modbus RTU 主站端口。
  /// 只修改原生模型，不访问串口或设备；设备必须属于当前工程，且原生驱动确实提供 4X 字寄存器。
  /// 新式地址沿用原生地址构造器：以驱动的组合 ID 和字宽构造完整 RegisterIdentity；旧式地址使用组合 ID 65540。
  /// </summary>
  /// <param name="a">ref、device_id、station(1..247)、address(1..65536)，位指示地址另外提供 bit(0..15)。</param>
  /// <param name="view">当前原生设计视图，用于验证归属和沿用页面撤销事务。</param>
  /// <returns>实际回读的设备、站号、4X 地址、位及数据类型；保存由调用方统一处理。</returns>
  static object ConfigureModbusRtuAddress(Dictionary<string,object>a,object view){
   var address=Ref(a);string type=address.GetType().FullName;
   bool legacy=type=="Flexem.Studio.Models.HMI.AddressInfo";
   if(!legacy&&type!="Flexem.Studio.Hmi.Models.Address.AddressData")throw new ArgumentException("Expected an AddressInfo or AddressData handle");
   var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))
    throw new ArgumentException("Address must belong to the active page or its draft");
   Guid deviceId;
   if(!a.ContainsKey("device_id")||!Guid.TryParse(S(a,"device_id"),out deviceId)||deviceId==Guid.Empty)
    throw new ArgumentException("device_id must be a non-empty current-project RTU device UUID");
   uint station=ModbusRtuInteger(a,"station",1,247),main=ModbusRtuInteger(a,"address",1,65536);
   bool asBit=a.ContainsKey("bit");uint bit=asBit?ModbusRtuInteger(a,"bit",0,15):0;
   var raw=legacy?address:Member(address,"Raw");if(raw==null)throw new ArgumentException("Address Raw is not initialized");
   // 保留控件原来的位/字用途，不把数值输入转换成指示器，也不把位指示转换成数值地址。
   string kind=Convert.ToString(Member(address,"AddressType"));
   if(kind!=(asBit?"Bit":"Word"))throw new ArgumentException(asBit?"bit requires an existing Bit address":"A Bit address requires an explicit holding-register bit");
   // 高级引用会改变实际地址含义；此专用入口拒绝它们，不能静默清除用户配置。
   foreach(var target in new[]{address,raw}.Distinct())foreach(string flag in new[]{"IsLabelAddress","UseIndex","UseStationAddress","UseStationReference","UseTagByteReference","UseOffset","UseAddressReference","IsCombinedBits","IsVariableTagDevice","IsFormula"}){
    var property=target.GetType().GetProperty(flag);
    if(property!=null&&property.PropertyType==typeof(bool)&&(bool)property.GetValue(target,null))
     throw new ArgumentException("RTU configuration requires a direct address; advanced option is active: "+flag);
   }
   // 依据当前工程现有物理端口查找身份，不创建端口，也不接受其他工程或已禁用的设备 UUID。
   var ports=(IEnumerable)Member(Member(Member(CurrentProject(),"HMIInfo"),"LocalConnectionInfo"),"Ports");
   var matches=ports.Cast<object>().Where(p=>(Guid)Member(p,"DeviceId")==deviceId).ToArray();
   if(matches.Length!=1)throw new ArgumentException("RTU device identity must match exactly one current-project serial port");
   var port=matches[0];
   if(!(bool)Member(port,"IsUsed")||Convert.ToInt32(Member(port,"PLCID"))!=4||Convert.ToString(Member(port,"PLCName"))!="Modbus RTU"||Convert.ToString(Member(port,"Mode"))!="Master")
    throw new ArgumentException("The serial port must be enabled with Modbus RTU PLCID 4 in Master mode");
   if((bool)Member(port,"UseAddressStation"))throw new ArgumentException("The RTU port must use fixed station numbers instead of an address-controlled station");
   // 读取已安装驱动的公开配置，证实 4X 为 Word，防止错误使用线圈或其他驱动的寄存器 ID。
   var configuration=CallNative(Member(PageServices(),"DeviceConfigurationService"),"GetSerialPlcConfiguration",4);
   if(configuration==null||Convert.ToInt32(Member(configuration,"ID"))!=4||Convert.ToString(Member(configuration,"Name"))!="Modbus RTU")
    throw new InvalidOperationException("The current project has no matching native Modbus RTU configuration");
   var width=Enum.Parse(Native("Flexem.Studio.Hmi.Device.Configuration.AddressWidthType"),"Word");
   var register=CallNative(configuration,"GetRegister",(uint)4,width);
   const uint combinedRegisterId=65540;
   if(register==null||Convert.ToUInt32(Member(register,"Id"))!=combinedRegisterId||Convert.ToString(Member(register,"Name"))!="4X"||Convert.ToString(Member(register,"AddressWidth"))!="Word")
    throw new InvalidOperationException("Native Modbus RTU 4X Word register verification failed");
   // AddressRawData 的原生构造器将 CombineRegisterId 的结果直接传入 RegisterIdentity(id,width)。
   // FromCombinedRegisterId 是另一种解码工厂，会将 65540 拆成 Id=4；该身份不能通过实际数值控件编译。
   // 所以此处保留官方 IRegister.Id=65540，与原生地址选择器写入和已有效的本地 65791 身份一致。
   object registerValue=legacy?(object)combinedRegisterId:Activator.CreateInstance(Native("Flexem.Studio.Hmi.Device.Configuration.RegisterIdentity"),new object[]{Convert.ToUInt32(Member(register,"Id")),width});
   if(!legacy&&(Convert.ToUInt32(Member(registerValue,"Id"))!=combinedRegisterId||Convert.ToString(Member(registerValue,"AddressWidthType"))!="Word"))
    throw new InvalidOperationException("Native 4X RegisterIdentity constructor returned an unexpected identity");
   object dataType=Member(raw,"DataType");
   string addressRef=S(a,"ref"),prefix=legacy?"":"Raw.";
   // 全部字段先由统一批量入口预检再写入。附着页面使用一个原生撤销组；草稿失败恢复原值。
   // Raw.DataType 最后回写原值，保留现有原始地址类型；AddressData 顶层的独立 DataType 完全不修改。
   // 新式使用地址根的 Raw.* 路径，让批量入口能发现前序 setter 是否替换了 Raw 子对象。
   var edits=new List<Dictionary<string,object>>{
    Obj("ref",addressRef,"member",prefix+"DeviceId","value",deviceId),
    Obj("ref",addressRef,"member",prefix+(legacy?"StationNO":"StationNo"),"value",station),
    Obj("ref",addressRef,"member",prefix+"RegisterId","value",registerValue),
    Obj("ref",addressRef,"member",prefix+"MainAddress","value",main),
    Obj("ref",addressRef,"member",prefix+"SubAddress","value",bit),
    Obj("ref",addressRef,"member",prefix+(legacy?"UseByteReference":"UseWordRegisterAsBit"),"value",asBit)
   };
   PreserveAddressDataType(edits,addressRef,prefix,raw,legacy,dataType);
   var changed=(Dictionary<string,object>)SetModelProperties(Obj("changes",edits.ToArray()));
   // 旧模型持久化显示缩写与规则结果；与既有本地地址入口保持相同的原生刷新流程。
   if(legacy){CallNative(address,"UpdateAbbreviation");CallNative(address,"UpdateDeviceAbbreviation");CallNative(address,"CheckRules");}
   var actualRegister=Member(raw,"RegisterId");
   return Obj("model",DescribeOwned(address,scope),"address_model",legacy?"AddressInfo":"AddressData","address_type",kind,
    "device_id",Convert.ToString(Member(raw,"DeviceId")),"port",Convert.ToString(Member(port,"PortName")),
    "station",Member(raw,legacy?"StationNO":"StationNo"),"register_id",combinedRegisterId,
    "native_register_id",legacy?actualRegister:Member(actualRegister,"Id"),"register_width","Word","address",Member(raw,"MainAddress"),
    "bit",asBit?Member(raw,"SubAddress"):null,"word_as_bit",Member(raw,legacy?"UseByteReference":"UseWordRegisterAsBit"),
    "data_type",Convert.ToString(Member(raw,"DataType")),"native_undo_transaction",changed["native_undo_transaction"],
    "persistence","save_project_to_persist","hardware_io",false);
  }
  /// <summary>
  /// 以原生 DTO 构造完整 Numeric Zoom 子模型，配置当前页或草稿数值控件的倍率和偏移。
  /// 两个数值运算开关独立，需一并启用；DecimalValue 保持原值，不推断它的运行时小数语义。
  /// 本接口仅改模型，是否与显示小数位叠加必须在离线验证工程中以已知原始值验证。
  /// </summary>
  static object ConfigureNumericZoom(Dictionary<string,object>a,object view){
   var model=Ref(a);
   if(model.GetType().FullName!="Flexem.Studio.Components.Parts.NumericCharPart.NumericCharInfo")throw new ArgumentException("Expected a native NumericCharInfo");
   var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))
    throw new ArgumentException("Numeric control must belong to the active page or its draft");
   var normal=Member(model,"NormalData");var numericOperator=Member(normal,"NumericOperator");
   if(numericOperator==null)throw new InvalidOperationException("The numeric operator parent is not initialized");
   var values=new Dictionary<string,double>();
   foreach(string key in new[]{"gain","offset"}){
    object supplied;if(!a.TryGetValue(key,out supplied)||supplied==null||supplied is bool||supplied is string)throw new ArgumentException(key+" must be a finite number");
    double value=Convert.ToDouble(supplied);if(Double.IsNaN(value)||Double.IsInfinity(value))throw new ArgumentException(key+" must be a finite number");
    values[key]=value;
   }
   object scaling;if(!a.TryGetValue("is_decimal_scaling",out scaling)||!(scaling is bool))throw new ArgumentException("is_decimal_scaling must be an explicit boolean");
   const string prefix="Flexem.Studio.Components.Parts.NumericCharNewPart.";
   var dto=Activator.CreateInstance(Native(prefix+"NumericOperatorSettingDto"));
   var zoom=Activator.CreateInstance(Native(prefix+"ZoomDto"));
   foreach(string field in new[]{"GainValue","OffsetValue"}){
    var variable=Activator.CreateInstance(Native("Flexem.Studio.Components.Common.VariableDto"));
    NativeSet(variable,"VariableType","Constant");NativeSet(variable,"IsConstant",true);NativeSet(variable,"Constant",values[field=="GainValue"?"gain":"offset"]);
    NativeSet(zoom,field,variable);
   }
   NativeSet(zoom,"IsDecimalScaling",scaling);NativeSet(dto,"ComputationType","Zoom");NativeSet(dto,"Zoom",zoom);
   var setting=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.NumericCharPart.NumericSet.NumericOperatorSettingData"),new[]{dto});
   // 完整子模型一次赋值，无需临时切换运算类型；不会留下 GainValue 或 OffsetValue 为空的半成品。
   string id=S(a,"ref");
   var changes=new[]{Obj("ref",id,"member","NormalData.NumericOperator.NumericOperator","value",setting),
    Obj("ref",id,"member","NormalData.NumericOperator.UseNumericalOperator","value",true),
    Obj("ref",id,"member","NormalData.UseNumericalOperator","value",true)};
   var changed=(Dictionary<string,object>)SetModelProperties(Obj("changes",changes));
   return Obj("model",DescribeOwned(model,scope),"computation","Zoom","gain",values["gain"],"offset",values["offset"],
    "is_decimal_scaling",scaling,"decimal_digits",Member(normal,"DecimalValue"),"native_undo_transaction",changed["native_undo_transaction"],
    "hardware_io",false,"persistence","save_project_to_persist","runtime_scaling_verified",false);
  }
  /// <summary>
  /// 以完整原生 DTO 修复数值上下限子对象。原生构造及 SaveTo 在 UseLimit=false 时省略 Min/Max，
  /// 因此本初始化器保留 UseLimit=true，关闭溢出取值和闪烁，避免空子模型再次导致窗口编译异常。
  /// 用户先选择 DataType 再调用本方法；本方法不改读地址、数据类型或数值倍率。
  /// </summary>
  static object ConfigureNumericLimits(Dictionary<string,object>a,object view){
   var model=Ref(a);
   if(model.GetType().FullName!="Flexem.Studio.Components.Parts.NumericCharPart.NumericCharInfo")throw new ArgumentException("Expected a native NumericCharInfo");
   var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))
    throw new ArgumentException("Numeric control must belong to the active page or its draft");
   object used;
   if(!a.TryGetValue("use_limit",out used)||!(used is bool)||!(bool)used)
    throw new ArgumentException("use_limit must be true: native UseLimit=false omits MinLimit/MaxLimit during construction and persistence");
   var bounds=new Dictionary<string,double>();
   foreach(string key in new[]{"min","max"}){
    object supplied;if(!a.TryGetValue(key,out supplied)||supplied==null||supplied is bool||supplied is string)throw new ArgumentException(key+" must be a finite number");
    double number=Convert.ToDouble(supplied);if(Double.IsNaN(number)||Double.IsInfinity(number))throw new ArgumentException(key+" must be a finite number");
    bounds[key]=number;
   }
   if(bounds["min"]>bounds["max"])throw new ArgumentException("min must not exceed max");
   var normalData=model.GetType().GetProperty("NormalData")!=null?Member(model,"NormalData"):null;
   string effectiveDt="";
   object syncedNormalDt=null;
   if(normalData!=null){
    var dtProp=normalData.GetType().GetProperty("DataType");
    object normalDt=dtProp!=null?dtProp.GetValue(normalData,null):null;
    object readAddr=normalData.GetType().GetProperty("ReadAddress")!=null?Member(normalData,"ReadAddress"):null;
    object readDt=readAddr!=null&&readAddr.GetType().GetProperty("DataType")!=null?Member(readAddr,"DataType"):null;
    string nStr=normalDt==null?"":Convert.ToString(normalDt);
    string rStr=readDt==null?"":Convert.ToString(readDt);
    if(!String.IsNullOrEmpty(rStr)&&rStr!="UInt16"&&nStr=="UInt16"&&dtProp.GetSetMethod()!=null){
     syncedNormalDt=readDt;
     effectiveDt=rStr;
    }else{
     effectiveDt=nStr;
    }
   }
   if(bounds["min"]<0&&(effectiveDt.StartsWith("UInt",StringComparison.Ordinal)||new[]{"BCD16","BCD32","Hex16","Hex32","Binary16","Binary32","OCT16","OCT32"}.Contains(effectiveDt)))
    throw new ArgumentException("Negative numeric_limits.min requires a signed DataType (e.g. Int16/Int32/Single) on NormalData.DataType, got "+effectiveDt);
   double dtMin=0.0,dtMax=0.0;bool hasRange=true;
   switch(effectiveDt){
    case "Int16":dtMin=-32768.0;dtMax=32767.0;break;
    case "UInt16":case "Hex16":case "Binary16":case "OCT16":dtMin=0.0;dtMax=65535.0;break;
    case "BCD16":dtMin=0.0;dtMax=9999.0;break;
    case "Int32":dtMin=-2147483648.0;dtMax=2147483647.0;break;
    case "UInt32":case "Hex32":case "Binary32":case "OCT32":dtMin=0.0;dtMax=4294967295.0;break;
    case "BCD32":dtMin=0.0;dtMax=99999999.0;break;
    case "UInt64":dtMin=0.0;dtMax=18446744073709551615.0;break;
    case "Single":dtMin=(double)Single.MinValue;dtMax=(double)Single.MaxValue;break;
    default:hasRange=false;break;
   }
   if(hasRange&&(bounds["min"]<dtMin||bounds["max"]>dtMax))
    throw new ArgumentException("numeric_limits ["+bounds["min"]+", "+bounds["max"]+"] exceeds valid range ["+dtMin+", "+dtMax+"] for DataType "+effectiveDt);
   var parents=new List<Tuple<string,object>>();
   foreach(string name in new[]{"NormalData","NumericSetingData"}){
    var property=model.GetType().GetProperty(name);
    if(property==null||property.GetGetMethod()==null)continue;
    var parent=Member(model,name);
    // 某些版本旧名与新名是同一模型别名，必须去重，不能对同一原生属性重复批量写入。
    if(parent!=null&&parent.GetType().GetProperty("NumericLimit")!=null&&!parents.Any(p=>Object.ReferenceEquals(p.Item2,parent)))parents.Add(Tuple.Create(name,parent));
   }
   if(parents.Count==0)throw new InvalidOperationException("The numeric model has no supported limit parent");
   var changes=new List<object>();var paths=new List<string>();
   if(syncedNormalDt!=null)changes.Add(Obj("ref",S(a,"ref"),"member","NormalData.DataType","value",syncedNormalDt));
   foreach(var parent in parents){
    var dto=Activator.CreateInstance(Native("Flexem.Studio.Components.Common.NumericLimit.NumericLimitDto"));
    NativeSet(dto,"UseLimit",true);
    foreach(string flag in new[]{"OverflowMinValue","OverflowMaxValue","OverflowMinBlink","OverflowMaxBlink"})NativeSet(dto,flag,false);
    foreach(string field in new[]{"MinLimit","MaxLimit"}){
     var variable=Activator.CreateInstance(Native("Flexem.Studio.Components.Common.VariableDto"));
     NativeSet(variable,"VariableType","Constant");NativeSet(variable,"IsConstant",true);
     // 保留调用方数值对象的类型；不构造多余的变量地址，也不留下没有 Raw 的占位地址。
     NativeSet(variable,"Constant",a[field=="MinLimit"?"min":"max"]);NativeSet(variable,"Variable",null);
     NativeSet(dto,field,variable);
    }
    var limit=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Common.NumericLimit.NumericLimitData"),new[]{dto});
    if(Member(limit,"MinLimit")==null||Member(limit,"MaxLimit")==null)throw new InvalidOperationException("Native numeric limit construction left empty bounds");
    string path=parent.Item1+".NumericLimit";paths.Add(path);changes.Add(Obj("ref",S(a,"ref"),"member",path,"value",limit));
   }
   var changed=(Dictionary<string,object>)SetModelProperties(Obj("changes",changes.ToArray()));
   return Obj("model",DescribeOwned(model,scope),"min",a["min"],"max",a["max"],"use_limit",true,
    "overflow_value",false,"overflow_blink",false,"initialized_paths",paths.ToArray(),"native_undo_transaction",changed["native_undo_transaction"],
    "hardware_io",false,"persistence","save_project_to_persist");
  }
  static object ConfigureBitSwitch(Dictionary<string,object>a,object view) {
   var model=Ref(a);
   if(model.GetType().FullName!="Flexem.Studio.Components.Parts.SwitchPart.SwitchInfo")throw new ArgumentException("Expected a native SwitchInfo model");
   var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))throw new ArgumentException("Switch must belong to the current page or one of its drafts");
   string mode=S(a,"action");if(!new[]{"On","Off","Switch"}.Contains(mode))throw new ArgumentException("action must be On, Off or Switch");
   object rawValue=a["address"];if(rawValue==null||rawValue is bool||rawValue is string)throw new ArgumentException("address must be an unsigned integer");
   double number=Convert.ToDouble(rawValue);if(Double.IsNaN(number)||Double.IsInfinity(number)||number<0||number>UInt32.MaxValue||Math.Truncate(number)!=number)throw new ArgumentException("address must be an unsigned integer");
   var settings=Member(model,"SwitchSettings");var actions=Member(settings,"ActionList");
   if(actions==null)throw new InvalidOperationException("Switch action list is not initialized");
   if(((IEnumerable)actions).Cast<object>().Any())throw new InvalidOperationException("This initializer requires an empty action list; existing switch actions were preserved");
   var devices=Member(PageServices(),"DeviceService");
   var address=PageStatic("Flexem.Studio.Hmi.Models.Address.AddressData","CreateBit",devices);
   var raw=Member(address,"Raw");NativeSet(raw,"MainAddress",Convert.ToUInt32(number));
   var action=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.SwitchNew.BitSwitchActions.BitSwitchActionData"));
   NativeSet(action,"ExecutionCondition","Action");NativeSet(action,"Action","KeyDown");NativeSet(action,"Function","Bit");NativeSet(action,"FuncType",mode);NativeSet(action,"PulseWidth",2);NativeSet(action,"Address",address);
   var owner=OwningView(S(a,"ref"));object group=owner==null?null:BeginModelChange(owner,"MCP: bit switch action");
   try{NativeSet(settings,"UseSwitch",true);CallNative(actions,"Add",action);if(group!=null)CallNative(group,"Commit");}
   catch{if(group!=null)CallNative(group,"Abort");throw;}
   return Obj("model",DescribeOwned(model,scope),"action",DescribeOwned(action,scope),"function",mode,"trigger","KeyDown","local_device_id",Member(raw,"DeviceId"),"register",DescribeOwned(Member(raw,"RegisterId"),scope),"address",Member(raw,"MainAddress"),"action_count",((IEnumerable)actions).Cast<object>().Count(),"native_undo_transaction",group!=null,"persistence","save_project_to_persist","execution_mode",ExecutionMode);
  }
  static object ConfigureTrendSampling(Dictionary<string,object>a,object view){
   var model=Ref(a);if(model.GetType().GetProperty("SamplingChannel")==null)throw new ArgumentException("Expected a sampling-backed curve model");
   var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))throw new ArgumentException("Trend must belong to the active page or draft");
   var trendProperty=model.GetType().GetProperty("TrendChartNormalInfo");
   var diskProperty=model.GetType().GetProperty("NormalInfo");
   var normalObject=trendProperty==null?(diskProperty==null?null:diskProperty.GetValue(model,null)):trendProperty.GetValue(model,null);
   if(normalObject==null||normalObject.GetType().GetProperty("PauseAddress")==null)throw new ArgumentException("Expected a trend or disk curve model");
   var pause=Member(normalObject,"PauseAddress");
   if(pause==null||(Guid)Member(pause,"DeviceId")==Guid.Empty||Convert.ToUInt32(Member(pause,"RegisterId"))==0)throw new ArgumentException("Configure the curve PauseAddress before binding sampling; use fstudio_address_configure_local");
   Guid id;if(!Guid.TryParse(S(a,"sample_id"),out id))throw new ArgumentException("Invalid sample_id");
   var collection=Member(Member(Member(CurrentProject(),"HMIConfigInfo"),"DataSampleConfigInfo"),"DataSampleInfos");
   var sample=((IEnumerable)collection).Cast<object>().SingleOrDefault(x=>(Guid)Member(x,"Id")==id);if(sample==null)throw new ArgumentException("Sampling group does not exist");
   if(!(bool)Member(Member(sample,"PropertyInfo"),"UseSerialAddress"))throw new ArgumentException("This binding requires serial sampling channels");
   var channels=((IEnumerable)Member(Member(sample,"ChannelConfigInfo"),"ChannelInfos")).Cast<object>().ToArray();if(channels.Length==0)throw new ArgumentException("Sampling group has no channels");
   var sampling=Member(model,"SamplingChannel");var old=Member(sampling,"Configures");if(old!=null&&((IEnumerable)old).Cast<object>().Any())throw new ArgumentException("Trend already has channel configuration; refusing to overwrite");
   var configs=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.SamplingChannel.SamplingChannelConfigureDataList"));
   foreach(var channel in channels){
    var setting=Activator.CreateInstance(Native("Flexem.Studio.Components.Parts.SamplingChannel.SamplingChannelSettingDto"));
    foreach(string bound in new[]{"MinValue","MaxValue"}){var variable=Activator.CreateInstance(Native("Flexem.Studio.Components.Common.VariableDto"));NativeSet(variable,"VariableType",0);NativeSet(variable,"Constant",bound=="MinValue"?0:100);NativeSet(setting,bound,variable);}
    var dto=Activator.CreateInstance(Native("Flexem.Studio.Components.Parts.SamplingChannel.SamplingChannelConfigureDto"));NativeSet(dto,"Id",Member(channel,"ChannelId"));NativeSet(dto,"IsUse",true);NativeSet(dto,"ChannelSetting",setting);
    var data=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.SamplingChannel.SamplingChannelConfigureData"),new[]{dto});CallNative(configs,"Add",data);
   }
   var handle=(Dictionary<string,object>)DescribeOwned(sampling,scope);var configHandle=DescribeOwned(configs,scope);var normal=(Dictionary<string,object>)DescribeOwned(normalObject,scope);
   var changes=new List<Dictionary<string,object>>{Obj("ref",S(handle,"$ref"),"member","SampleId","value",id.ToString()),Obj("ref",S(handle,"$ref"),"member","Configures","value",configHandle)};
   if(normalObject.GetType().GetProperty("DisplayType")!=null)changes.Add(Obj("ref",S(normal,"$ref"),"member","DisplayType","value","Immediate"));
   var scaleProperty=model.GetType().GetProperty("TrendChartScaleInfo");
   var scaleObject=scaleProperty==null?null:scaleProperty.GetValue(model,null);
   if(scaleObject!=null&&scaleObject.GetType().GetProperty("ChannelValue")!=null){var scale=(Dictionary<string,object>)DescribeOwned(scaleObject,scope);changes.Add(Obj("ref",S(scale,"$ref"),"member","ChannelValue","value",Member(channels[0],"ChannelId")));}
   var result=SetModelProperties(Obj("changes",changes.ToArray()));return Obj("curve_type",model.GetType().FullName,"sample_id",id.ToString(),"channels",channels.Length,"properties",result,"runtime","not_executed");
  }
  static object TryDesignerService(object context,string type){
   if(context==null)return null;
   var svcProp=context.GetType().GetProperty("Services");
   var services=svcProp==null?null:svcProp.GetValue(context,null);
   if(services==null)return null;
   var contract=Native(type);
   return contract==null?null:CallNative(services,"GetService",contract);
  }
  static void UnregisterGroupGraphicChildren(object container,object groupRegistry){
   var containerType=Native("Flexem.Studio.GraphicsDesign.IGraphicContainer");
   if(container==null||groupRegistry==null||!containerType.IsInstanceOfType(container))return;
   foreach(var child in ((IEnumerable)Member(container,"Graphicses")).Cast<object>().ToArray()){
    CallNative(groupRegistry,"UnregisterGroupGraphic",container,child);
    if(containerType.IsInstanceOfType(child))UnregisterGroupGraphicChildren(child,groupRegistry);
   }
  }
  static void DeleteCanvasGraphicsNative(object view,object page,object[] targets,object[] expected,string transactionTitle){
   var collection=Member(page,"Graphicses");
   var dcProp=view==null?null:view.GetType().GetProperty("DesignContext");
   var context=dcProp==null?null:dcProp.GetValue(view,null);
   var graphicsProvider=TryDesignerService(context,"Flexem.Studio.GraphicsDesign.IGraphicsProvider");
   var rootRegistry=TryDesignerService(context,"Flexem.Studio.GraphicsDesign.IRootGraphicRegistry");
   var groupRegistry=TryDesignerService(context,"Flexem.Studio.GraphicsDesign.IGroupGraphicRegistry");
   var graphicBinder=TryDesignerService(context,"Flexem.Studio.GraphicsDesign.IGraphicBinder");
   var designItemType=Native("ICSharpCode.WpfDesign.DesignItem");
   var designPairs=new List<Tuple<object,object>>();
   if(context!=null&&graphicsProvider!=null&&rootRegistry!=null&&graphicBinder!=null&&designItemType!=null){
    foreach(var target in targets){
     var di=CallNative(graphicsProvider,"GetDesignItem",target);
     if(di!=null&&Member(di,"Parent")!=null)designPairs.Add(Tuple.Create(target,di));
    }
   }
   var group=BeginModelChange(view,transactionTitle);
   try{
    if(designPairs.Count>0){
     var typedList=(IList)Activator.CreateInstance(typeof(List<>).MakeGenericType(designItemType));
     foreach(var pair in designPairs)typedList.Add(pair.Item2);
     bool prevBinding=(bool)Member(graphicBinder,"EnableBinding");
     try{
      NativeSet(graphicBinder,"EnableBinding",false);
      Native("ICSharpCode.WpfDesign.Designer.ModelTools").GetMethod("DeleteComponents").Invoke(null,new object[]{typedList});
      foreach(var pair in designPairs){
       UnregisterGroupGraphicChildren(pair.Item1,groupRegistry);
       CallNative(rootRegistry,"UnregisterRootGraphic",pair.Item2);
      }
     }finally{NativeSet(graphicBinder,"EnableBinding",prevBinding);}
    }
    foreach(var target in targets){
     if(((IEnumerable)collection).Cast<object>().Any(x=>Object.ReferenceEquals(x,target)))CallNative(collection,"Remove",target);
    }
    var after=((IEnumerable)collection).Cast<object>().ToArray();
    if(after.Length!=expected.Length||after.Where((x,i)=>!Object.ReferenceEquals(x,expected[i])).Any())
     throw new InvalidOperationException("Native removal changed unexpected collection entries");
    CallNative(group,"Commit");
   }catch(Exception error){try{CallNative(group,"Abort");}catch(Exception rollback){throw new AggregateException("Graphic removal and rollback failed",error,rollback);}throw;}
  }
  static object RemoveCanvasGraphic(Dictionary<string,object>a,object view,object page){
   var item=Ref(a);
   var collection=Member(page,"Graphicses");
   var before=((IEnumerable)collection).Cast<object>().ToArray();
   int index=Array.FindIndex(before,x=>Object.ReferenceEquals(x,item));
   if(index<0)throw new ArgumentException("Graphic handle is not an element of the active page canvas");
   var expected=before.Where(x=>!Object.ReferenceEquals(x,item)).ToArray();
   DeleteCanvasGraphicsNative(view,page,new[]{item},expected,"MCP: remove canvas graphic");
   return Obj("removed",true,"index",index,"remaining_count",((IEnumerable)collection).Cast<object>().Count(),
    "graphic_type",item.GetType().FullName,"comment",Member(item,"Comment"),"page_uuid",PageUuid(page).ToString(),
    "dirty",Member(view,"IsDirty"),"native_undo_transaction",true,"persistence","save_project_to_persist","runtime","not_executed");
  }

  /// <summary>将当前页或草稿的直接地址绑定到已配置的 Modbus_TCP (PLCID 400) 设备。</summary>
  static object ConfigureModbusTcpAddress(Dictionary<string,object>a,object view){
   var address=Ref(a);string type=address.GetType().FullName;
   bool legacy=type=="Flexem.Studio.Models.HMI.AddressInfo";
   if(!legacy&&type!="Flexem.Studio.Hmi.Models.Address.AddressData")throw new ArgumentException("Expected an AddressInfo or AddressData handle");
   var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))
    throw new ArgumentException("Address must belong to the active page or its draft");
   Guid deviceId;
   if(!a.ContainsKey("device_id")||!Guid.TryParse(S(a,"device_id"),out deviceId)||deviceId==Guid.Empty)
    throw new ArgumentException("device_id must be a non-empty current-project Modbus TCP device UUID");
   uint station=ModbusRtuInteger(a,"station",1,247),main=ModbusRtuInteger(a,"address",1,65536);
   bool asBit=a.ContainsKey("bit");uint bit=asBit?ModbusRtuInteger(a,"bit",0,15):0;
   var raw=legacy?address:Member(address,"Raw");if(raw==null)throw new ArgumentException("Address Raw is not initialized");
   string kind=Convert.ToString(Member(address,"AddressType"));
   if(kind!=(asBit?"Bit":"Word"))throw new ArgumentException(asBit?"bit requires an existing Bit address":"A Bit address requires an explicit holding-register bit");
   foreach(var target in new[]{address,raw}.Distinct())foreach(string flag in new[]{"IsLabelAddress","UseIndex","UseStationAddress","UseStationReference","UseTagByteReference","UseOffset","UseAddressReference","IsCombinedBits","IsVariableTagDevice","IsFormula"}){
    var property=target.GetType().GetProperty(flag);
    if(property!=null&&property.PropertyType==typeof(bool)&&(bool)property.GetValue(target,null))
     throw new ArgumentException("Modbus TCP configuration requires a direct address; advanced option is active: "+flag);
   }
   string actualKind,devLabel;object configuration;
   ResolveModbusDevice(deviceId,"modbus_tcp",out actualKind,out devLabel,out configuration);
   uint combinedRegisterId=ResolveModbus4XRegister(configuration,"Modbus_TCP");
   var width=Enum.Parse(Native("Flexem.Studio.Hmi.Device.Configuration.AddressWidthType"),"Word");
   object registerValue=legacy?(object)combinedRegisterId:Activator.CreateInstance(Native("Flexem.Studio.Hmi.Device.Configuration.RegisterIdentity"),new object[]{combinedRegisterId,width});
   object dataType=Member(raw,"DataType");
   string addressRef=S(a,"ref"),prefix=legacy?"":"Raw.";
   var edits=new List<Dictionary<string,object>>{
    Obj("ref",addressRef,"member",prefix+"DeviceId","value",deviceId),
    Obj("ref",addressRef,"member",prefix+(legacy?"StationNO":"StationNo"),"value",station),
    Obj("ref",addressRef,"member",prefix+"RegisterId","value",registerValue),
    Obj("ref",addressRef,"member",prefix+"MainAddress","value",main),
    Obj("ref",addressRef,"member",prefix+"SubAddress","value",bit),
    Obj("ref",addressRef,"member",prefix+(legacy?"UseByteReference":"UseWordRegisterAsBit"),"value",asBit)
   };
   PreserveAddressDataType(edits,addressRef,prefix,raw,legacy,dataType);
   var changed=(Dictionary<string,object>)SetModelProperties(Obj("changes",edits.ToArray()));
   if(legacy){CallNative(address,"UpdateAbbreviation");CallNative(address,"UpdateDeviceAbbreviation");CallNative(address,"CheckRules");}
   raw=legacy?address:Member(address,"Raw");
   var actualRegister=Member(raw,"RegisterId");
   return Obj("model",DescribeOwned(address,scope),"address_model",legacy?"AddressInfo":"AddressData","address_type",kind,
    "device_id",Convert.ToString(Member(raw,"DeviceId")),"alias",devLabel,
    "station",Member(raw,legacy?"StationNO":"StationNo"),"register_id",combinedRegisterId,
    "native_register_id",legacy?actualRegister:Member(actualRegister,"Id"),"register_width","Word","address",Member(raw,"MainAddress"),
    "bit",asBit?Member(raw,"SubAddress"):null,"word_as_bit",Member(raw,legacy?"UseByteReference":"UseWordRegisterAsBit"),
    "data_type",Convert.ToString(Member(raw,"DataType")),"native_undo_transaction",changed["native_undo_transaction"],
    "persistence","save_project_to_persist","hardware_io",false);
  }

  /// <summary>为空动作列表的 SwitchInfo 配置完整窗口切换/关闭/弹窗/返回动作，支持已提交控件和草稿。</summary>
  static object ConfigureWindowSwitchOnModel(Dictionary<string,object>a,object model,object scope){
   if(model.GetType().FullName!="Flexem.Studio.Components.Parts.SwitchPart.SwitchInfo")throw new ArgumentException("Expected a native SwitchInfo model");
   string operType=a.ContainsKey("oper_type")?S(a,"oper_type"):"Switch";
   if(!new[]{"Switch","Close","Popup","Return","ControlBar","BackHome","RevokeSwitch"}.Contains(operType))
    throw new ArgumentException("oper_type must be Switch, Close, Popup, Return, ControlBar, BackHome or RevokeSwitch");
   string trigger=a.ContainsKey("trigger")?S(a,"trigger"):"KeyDown";
   if(trigger!="KeyDown"&&trigger!="KeyUp")throw new ArgumentException("trigger must be KeyDown or KeyUp");
   Guid windowId=Guid.Empty;
   if(a.ContainsKey("window_uuid")&&a["window_uuid"]!=null&&!String.IsNullOrWhiteSpace(Convert.ToString(a["window_uuid"]))){
    if(!Guid.TryParse(S(a,"window_uuid"),out windowId)||windowId==Guid.Empty)throw new ArgumentException("window_uuid must be a valid non-empty page UUID");
    var manager=Member(PageWindowService(),"WindowManager");
    if(!(bool)CallNative(manager,"Exists",windowId))throw new ArgumentException("Target window does not exist: "+windowId);
   }else if(operType=="Switch"||operType=="Popup"){
    throw new ArgumentException("window_uuid is required when oper_type is "+operType);
   }
   bool autoPwd=a.ContainsKey("auto_popup_password")&&Convert.ToBoolean(a["auto_popup_password"]);
   var settings=Member(model,"SwitchSettings");var actions=Member(settings,"ActionList");
   if(actions==null)throw new InvalidOperationException("Switch action list is not initialized");
   if(((IEnumerable)actions).Cast<object>().Any())throw new InvalidOperationException("This initializer requires an empty action list; existing switch actions were preserved");
   var dto=PageStatic("Flexem.Studio.Components.Parts.SwitchNew.WindowOperSwitchActionDto","Default");
   var action=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.SwitchNew.WindowOperSwitchActions.WindowOperSwitchActionData"),new object[]{dto});
   NativeSet(action,"ExecutionCondition","Action");
   NativeSet(action,"Action",trigger);
   NativeSet(action,"Function","Window");
   NativeSet(action,"FuncType",operType);
   NativeSet(action,"Window",windowId);
   NativeSet(action,"IsAutoPopupPasswordWindow",autoPwd);
   var draft=scope as DrawingDraft;
   var owner=draft==null?scope:draft.CommittedView;
   object group=owner==null?null:BeginModelChange(owner,"MCP: window switch action");
   try{NativeSet(settings,"UseSwitch",true);CallNative(actions,"Add",action);if(group!=null)CallNative(group,"Commit");}
   catch{if(group!=null)CallNative(group,"Abort");throw;}
   return Obj("model",DescribeOwned(model,scope),"action",DescribeOwned(action,scope),"oper_type",operType,"window_uuid",windowId==Guid.Empty?null:windowId.ToString(),"trigger",trigger,"action_count",((IEnumerable)actions).Cast<object>().Count(),"native_undo_transaction",group!=null,"persistence","save_project_to_persist");
  }

  static object ConfigureWindowSwitch(Dictionary<string,object>a,object view){
   var model=Ref(a);var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))
    throw new ArgumentException("Switch must belong to the current page or one of its drafts");
   return ConfigureWindowSwitchOnModel(a,model,scope);
  }

  static object MakeConstantVariableDto(double val){
   var v=Activator.CreateInstance(Native("Flexem.Studio.Components.Common.VariableDto"));
   NativeSet(v,"VariableType","Constant");
   NativeSet(v,"IsConstant",true);
   NativeSet(v,"Constant",val);
   return v;
  }

  /// <summary>为空动作列表的 SwitchInfo 配置完整字开关动作（写常数 / 加 / 减，支持本地 LW 与 Modbus 4X）。</summary>
  static object ConfigureWordSwitchOnModel(Dictionary<string,object>a,object model,object scope){
   if(model.GetType().FullName!="Flexem.Studio.Components.Parts.SwitchPart.SwitchInfo")throw new ArgumentException("Expected a native SwitchInfo model");
   string mode=a.ContainsKey("mode")?S(a,"mode"):"Constant";
   if(mode!="Constant"&&mode!="Add"&&mode!="Subtract")throw new ArgumentException("mode must be Constant, Add or Subtract");
   string trigger=a.ContainsKey("trigger")?S(a,"trigger"):"KeyDown";
   if(trigger!="KeyDown"&&trigger!="KeyUp")throw new ArgumentException("trigger must be KeyDown or KeyUp");
   string loop=a.ContainsKey("loop")&&a["loop"]!=null?S(a,"loop"):"None";
   if(loop!="None"&&loop!="ForwardLoop"&&loop!="ReverseLoop")throw new ArgumentException("loop must be None, ForwardLoop or ReverseLoop");
   string dataType=a.ContainsKey("data_type")&&a["data_type"]!=null?S(a,"data_type"):"UInt16";
   var dtEnum=Enum.Parse(Native("Flexem.Studio.Hmi.DataType"),dataType);
   double val=BatchNumber(a["value"],"value",-1e12,1e12,false);
   double? minVal=a.ContainsKey("min_value")&&a["min_value"]!=null?(double?)BatchNumber(a["min_value"],"min_value",-1e12,1e12,false):null;
   double? maxVal=a.ContainsKey("max_value")&&a["max_value"]!=null?(double?)BatchNumber(a["max_value"],"max_value",-1e12,1e12,false):null;
   if(minVal.HasValue&&maxVal.HasValue&&minVal.Value>maxVal.Value)throw new ArgumentException("min_value must not exceed max_value");
   uint mainAddr=Convert.ToUInt32(BatchNumber(a["address"],"address",0,UInt32.MaxValue,true));
   Guid? devId=null;
   if(a.ContainsKey("device_id")&&a["device_id"]!=null&&!String.IsNullOrWhiteSpace(Convert.ToString(a["device_id"]))){
    Guid parsed;if(!Guid.TryParse(S(a,"device_id"),out parsed)||parsed==Guid.Empty)throw new ArgumentException("device_id must be a valid non-empty UUID");
    devId=parsed;
   }
   var settings=Member(model,"SwitchSettings");var actions=Member(settings,"ActionList");
   if(actions==null)throw new InvalidOperationException("Switch action list is not initialized");
   if(((IEnumerable)actions).Cast<object>().Any())throw new InvalidOperationException("This initializer requires an empty action list; existing switch actions were preserved");

   var devices=Member(PageServices(),"DeviceService");
   var addrData=PageStatic("Flexem.Studio.Hmi.Models.Address.AddressData","CreateWord",devices,dtEnum,true);
   var raw=Member(addrData,"Raw");
   NativeSet(addrData,"DataType",dataType);
   NativeSet(raw,"DataType",dataType);
   uint? stationApplied=null;string devKind="local";
   if(!devId.HasValue){
    NativeSet(raw,"MainAddress",mainAddr);
   }else{
    uint station=ModbusRtuInteger(a,"station",1,247);
    if(mainAddr<1||mainAddr>65536)throw new ArgumentException("Modbus 4X address must be 1..65536");
    string devLabel;object plcConfig;
    ResolveModbusDevice(devId.Value,null,out devKind,out devLabel,out plcConfig);
    uint regId=ResolveModbus4XRegister(plcConfig,devKind);
    var width=Enum.Parse(Native("Flexem.Studio.Hmi.Device.Configuration.AddressWidthType"),"Word");
    var regIdentity=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Device.Configuration.RegisterIdentity"),new object[]{regId,width});
    NativeSet(raw,"DeviceId",devId.Value);
    NativeSet(raw,"StationNo",station);
    NativeSet(raw,"RegisterId",regIdentity);
    NativeSet(raw,"MainAddress",mainAddr);
    NativeSet(raw,"SubAddress",(uint)0);
    NativeSet(raw,"UseWordRegisterAsBit",false);
    stationApplied=station;
   }

   var usageDto=Activator.CreateInstance(Native("Flexem.Studio.Components.Parts.SwitchNew.WordSwitchActionUsageDto"));
   NativeSet(usageDto,"FuncType",mode);
   if(mode=="Constant"){
    var constDto=Activator.CreateInstance(Native("Flexem.Studio.Components.Parts.SwitchNew.ConstSetOperationDto"));
    NativeSet(constDto,"ConstSet",MakeConstantVariableDto(val));
    NativeSet(usageDto,"ConstSet",constDto);
   }else{
    var calcDto=Activator.CreateInstance(Native("Flexem.Studio.Components.Parts.SwitchNew.ManualCaculateOperationDto"));
    NativeSet(calcDto,"LoopDirection",loop);
    NativeSet(calcDto,"PluseWith",MakeConstantVariableDto(val));
    bool needLoop=loop!="None";
    if(mode=="Add"||needLoop)NativeSet(calcDto,"UpperLimit",MakeConstantVariableDto(maxVal??65535.0));
    if(mode=="Subtract"||needLoop)NativeSet(calcDto,"LowerLimit",MakeConstantVariableDto(minVal??0.0));
    NativeSet(usageDto,"ManualCaculate",calcDto);
   }
   var usageData=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.SwitchNew.WordSwitchActions.WordSwitchActionUsageData"),new object[]{usageDto});
   var action=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.SwitchNew.WordSwitchActions.WordSwitchActionData"));
   NativeSet(action,"ExecutionCondition","Action");
   NativeSet(action,"Action",trigger);
   NativeSet(action,"Function","Word");
   NativeSet(action,"Address",addrData);
   NativeSet(action,"Usage",usageData);

   var draft=scope as DrawingDraft;
   var owner=draft==null?scope:draft.CommittedView;
   object group=owner==null?null:BeginModelChange(owner,"MCP: word switch action");
   try{NativeSet(settings,"UseSwitch",true);CallNative(actions,"Add",action);if(group!=null)CallNative(group,"Commit");}
   catch{if(group!=null)CallNative(group,"Abort");throw;}
   return Obj("model",DescribeOwned(model,scope),"action",DescribeOwned(action,scope),"mode",mode,"value",val,"address",mainAddr,"device_kind",devKind,"device_id",Convert.ToString(Member(raw,"DeviceId")),"station",stationApplied,"data_type",dataType,"trigger",trigger,"action_count",((IEnumerable)actions).Cast<object>().Count(),"native_undo_transaction",group!=null,"persistence","save_project_to_persist");
  }

  static object ConfigureWordSwitch(Dictionary<string,object>a,object view){
   var model=Ref(a);var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))
    throw new ArgumentException("Switch must belong to the current page or one of its drafts");
   return ConfigureWordSwitchOnModel(a,model,scope);
  }

  /// <summary>在原生撤销事务内调整当前页控件的前后层级（ZIndex：置顶/置底/上移/下移）。</summary>
  static object ReorderCanvasGraphic(Dictionary<string,object>a,object view,object page){
   RequireBatchPage(a,page);
   var item=Ref(a);
   string action=S(a,"action");
   if(!new[]{"to_top","to_bottom","forward","backward"}.Contains(action))
    throw new ArgumentException("action must be to_top, to_bottom, forward or backward");
   var list=((IEnumerable)Member(page,"Graphicses")).Cast<object>().ToArray();
   int idx=Array.FindIndex(list,x=>Object.ReferenceEquals(x,item));
   if(idx<0)throw new ArgumentException("Graphic handle is not an element of the active page canvas");
   int oldZ=Convert.ToInt32(Member(item,"ZIndex"));
   var ordered=list.Select((m,i)=>new{Model=m,Index=i,Z=Convert.ToInt32(Member(m,"ZIndex"))}).OrderBy(x=>x.Z).ThenBy(x=>x.Index).Select(x=>x.Model).ToList();
   int pos=ordered.FindIndex(x=>Object.ReferenceEquals(x,item));
   var updates=new List<Tuple<object,int>>();
   if(action=="to_top"){
    int maxZ=list.Max(x=>Convert.ToInt32(Member(x,"ZIndex")));
    bool alreadyUniqueMax=oldZ==maxZ&&list.Count(x=>Convert.ToInt32(Member(x,"ZIndex"))==maxZ)==1;
    if(!alreadyUniqueMax)updates.Add(Tuple.Create(item,maxZ+1));
   }else if(action=="to_bottom"){
    int minZ=list.Min(x=>Convert.ToInt32(Member(x,"ZIndex")));
    bool alreadyUniqueMin=oldZ==minZ&&list.Count(x=>Convert.ToInt32(Member(x,"ZIndex"))==minZ)==1;
    if(!alreadyUniqueMin){
     if(minZ>1)updates.Add(Tuple.Create(item,minZ-1));
     else{
      ordered.RemoveAt(pos);ordered.Insert(0,item);
      for(int i=0;i<ordered.Count;i++){int targetZ=i+1;if(Convert.ToInt32(Member(ordered[i],"ZIndex"))!=targetZ)updates.Add(Tuple.Create(ordered[i],targetZ));}
     }
    }
   }else if(action=="forward"&&pos<ordered.Count-1){
    var next=ordered[pos+1];int nextZ=Convert.ToInt32(Member(next,"ZIndex"));
    if(nextZ>oldZ){updates.Add(Tuple.Create(item,nextZ));updates.Add(Tuple.Create(next,oldZ));}
    else{
     ordered.RemoveAt(pos);ordered.Insert(pos+1,item);
     for(int i=0;i<ordered.Count;i++){int targetZ=i+1;if(Convert.ToInt32(Member(ordered[i],"ZIndex"))!=targetZ)updates.Add(Tuple.Create(ordered[i],targetZ));}
    }
   }else if(action=="backward"&&pos>0){
    var prev=ordered[pos-1];int prevZ=Convert.ToInt32(Member(prev,"ZIndex"));
    if(prevZ<oldZ){updates.Add(Tuple.Create(item,prevZ));updates.Add(Tuple.Create(prev,oldZ));}
    else{
     ordered.RemoveAt(pos);ordered.Insert(pos-1,item);
     for(int i=0;i<ordered.Count;i++){int targetZ=i+1;if(Convert.ToInt32(Member(ordered[i],"ZIndex"))!=targetZ)updates.Add(Tuple.Create(ordered[i],targetZ));}
    }
   }
   if(updates.Count>0){
    var group=BeginModelChange(view,"MCP: reorder canvas graphic ("+action+")");
    try{
     foreach(var u in updates)NativeSet(u.Item1,"ZIndex",u.Item2);
     CallNative(group,"Commit");
    }catch(Exception error){
     try{CallNative(group,"Abort");}catch(Exception rollback){throw new AggregateException("Graphic reorder and rollback failed",error,rollback);}
     throw;
    }
   }
   int newZ=Convert.ToInt32(Member(item,"ZIndex"));
   return Obj("action",action,"old_z_index",oldZ,"new_z_index",newZ,"updated_count",updates.Count,"page_uuid",PageUuid(page).ToString(),"dirty",Member(view,"IsDirty"),"native_undo_transaction",updates.Count>0,"persistence","save_project_to_persist");
  }

  static bool GraphSupportsColorSpecs(object graph,List<Tuple<string,string>>colorSpecs){
   if(graph==null)return false;
   var statusesProp=graph.GetType().GetProperty("GraphStatuses");
   if(statusesProp==null)return false;
   var statusesVal=statusesProp.GetValue(graph,null) as IEnumerable;
   if(statusesVal==null)return false;
   var statuses=statusesVal.Cast<object>().ToArray();
   if(statuses.Length<colorSpecs.Count)return false;
   for(int i=0;i<colorSpecs.Count;i++){
    if(colorSpecs[i].Item1!=null){
     var pFill=statuses[i].GetType().GetProperty("CanChangeFillColor");
     if(pFill==null||!Convert.ToBoolean(pFill.GetValue(statuses[i],null)))return false;
    }
    if(colorSpecs[i].Item2!=null){
     var pBorder=statuses[i].GetType().GetProperty("CanChangeBorderColor");
     if(pBorder==null||!Convert.ToBoolean(pBorder.GetValue(statuses[i],null)))return false;
    }
   }
   return true;
  }
  static object ResolveColorableSwitchGallery(object graphProp,List<Tuple<string,string>>colorSpecs,out bool needsChange){
   var currentId=(Guid)Member(graphProp,"Id");
   var currentGraph=currentId==Guid.Empty?null:PageStatic("Flexem.Studio.HMI.GraphCategory","FindCurrentProjectGraph",currentId);
   var currentCount=((IEnumerable)Member(graphProp,"GraphStateInfos")).Cast<object>().Count();
   if(GraphSupportsColorSpecs(currentGraph,colorSpecs)&&currentCount>=colorSpecs.Count){
    needsChange=false;
    return null;
   }
   object chosen=null;
   // 模板默认的 button.fsvg 是静态图片，GetVectorGraphic(name) 在图库未打开时也常为空；直接用 FindCurrentProjectGraph(Guid) 按项目内置可着色图库 GUID 查找。
   var candidateGuids=new[]{
    new Guid("d1a3ddd9-abef-4b62-a4e1-028a0bfbddc3"), // Switch00102 / 开关001 (双态均可改色)
    new Guid("008d1a33-96fd-4ce7-896e-4f42348182de"), // Switch02002 / 开关020 (双态均可改色)
    new Guid("2a5c0892-0a28-4c3a-8d23-4109e9fdd5b5"), // button002 (状态0可改色)
    new Guid("cb9a998e-dcc1-4105-ae79-25bc57b98a3e"), // Frame002 (状态0可改色)
   };
   foreach(var gid in candidateGuids){
    var g=PageStatic("Flexem.Studio.HMI.GraphCategory","FindCurrentProjectGraph",gid);
    if(GraphSupportsColorSpecs(g,colorSpecs)){chosen=g;break;}
   }
   if(chosen==null){
    var projDir=System.IO.Path.GetDirectoryName(ProjectFile());
    var thumbFile=System.IO.Path.Combine(projDir,"HMI","Lib","Graphics","Thumbnails","ThumbnailConfigs.xml");
    if(System.IO.File.Exists(thumbFile)){
     var doc=new System.Xml.XmlDocument();
     doc.Load(thumbFile);
     var entries=doc.SelectNodes("//*[local-name()='KeyValueOfguidstring']");
     if(entries!=null){
      foreach(System.Xml.XmlNode node in entries){
       var keyNode=node.SelectSingleNode("*[local-name()='Key']");
       var valNode=node.SelectSingleNode("*[local-name()='Value']");
       string valText=valNode==null?"":valNode.InnerText??"";
       if(valText.IndexOf("indicator",StringComparison.OrdinalIgnoreCase)>=0||valText.Contains("指示灯"))continue;
       Guid gid;
       if(keyNode==null||!Guid.TryParse(keyNode.InnerText,out gid)||gid==Guid.Empty)continue;
       var g=PageStatic("Flexem.Studio.HMI.GraphCategory","FindCurrentProjectGraph",gid);
       if(GraphSupportsColorSpecs(g,colorSpecs)){chosen=g;break;}
      }
     }
    }
   }
   if(chosen==null)
    throw new InvalidOperationException("No project switch gallery supports the requested fill/border color overrides for "+colorSpecs.Count+" state(s)");
   needsChange=true;
   return chosen;
  }
  /// <summary>一次配置开关或指示灯的各状态文字、填充/边框颜色，以及可选的状态指示寄存器绑定。</summary>
  static object ConfigureSwitchAppearanceOnModel(Dictionary<string,object>a,object model,object scope,object view){
   if(model.GetType().FullName!="Flexem.Studio.Components.Parts.SwitchPart.SwitchInfo")throw new ArgumentException("Expected a native SwitchInfo model");
   bool hasLabels=a.ContainsKey("labels")&&a["labels"]!=null;
   bool hasColors=a.ContainsKey("colors")&&a["colors"]!=null;
   bool hasIndicator=a.ContainsKey("indicator")&&a["indicator"]!=null;
   if(!hasLabels&&!hasColors&&!hasIndicator)throw new ArgumentException("Provide at least one of labels, colors or indicator");

   string[] labelTexts=null;Dictionary<string,object> labelStyle=null;
   if(hasLabels){
    if(a["labels"] is string){labelTexts=new[]{(string)a["labels"]};}
    else{
     var arr=BatchArray(a,"labels",32,true);
     if(arr.Length==0)throw new ArgumentException("labels must contain 1..32 strings");
     labelTexts=arr.Select(x=>{var s=x as string;if(s==null||s.Length>512)throw new ArgumentException("Each labels entry must be a string <= 512 chars");return s;}).ToArray();
    }
    if(a.ContainsKey("label_style")&&a["label_style"]!=null){
     labelStyle=BatchObject(a["label_style"],"label_style");
     if(labelStyle.ContainsKey("font_size"))BatchNumber(labelStyle["font_size"],"label_style.font_size",8,120,false);
     if(labelStyle.ContainsKey("color"))RequireArgbColor(labelStyle["color"],"label_style.color");
     if(labelStyle.ContainsKey("bold")&&!(labelStyle["bold"] is bool))throw new ArgumentException("label_style.bold must be boolean");
     if(labelStyle.ContainsKey("font_name")&&(!(labelStyle["font_name"] is string)||String.IsNullOrWhiteSpace((string)labelStyle["font_name"])))throw new ArgumentException("label_style.font_name must be a non-empty string");
     if(labelStyle.ContainsKey("horizontal_alignment")&&!new[]{"Left","Center","Right"}.Contains(S(labelStyle,"horizontal_alignment")))throw new ArgumentException("label_style.horizontal_alignment must be Left, Center or Right");
     if(labelStyle.ContainsKey("vertical_alignment")&&!new[]{"Top","Center","Bottom"}.Contains(S(labelStyle,"vertical_alignment")))throw new ArgumentException("label_style.vertical_alignment must be Top, Center or Bottom");
    }
   }

   var colorSpecs=new List<Tuple<string,string>>();
   object graphProp=null;
   object[] stateInfos=null;
   if(hasColors){
    graphProp=Member(model,"GraphProperty");
    stateInfos=((IEnumerable)Member(graphProp,"GraphStateInfos")).Cast<object>().ToArray();
    if(stateInfos.Length==0){
     var draftObj=scope as DrawingDraft;
     object vm=draftObj!=null?draftObj.ViewModel:null;
     if(vm==null)vm=Native("Flexem.Studio.GraphicsDesigner.PropertyViewModelFactory").GetMethod("GetViewModel",BindingFlags.Public|BindingFlags.Static).Invoke(null,new[]{model});
     object swTool=(draftObj!=null&&draftObj.Tool!=null)?draftObj.Tool:Activator.CreateInstance(Native("Flexem.Studio.GraphicsDesigner.Tools.SwitchTool"));
     if(draftObj==null||draftObj.Tool==null)NativeSet(swTool,"IsIndicator",(bool)Member(model,"IsIndicator"));
     var beforeHook=ToolHook(swTool,"BeforeShowSetting",1);
     var afterHook=ToolHook(swTool,"AfterShowSetting",1);
     if(vm!=null&&beforeHook!=null){
      try{beforeHook.Invoke(swTool,new[]{vm});}
      finally{if(afterHook!=null)afterHook.Invoke(swTool,new[]{vm});}
     }
     stateInfos=((IEnumerable)Member(graphProp,"GraphStateInfos")).Cast<object>().ToArray();
    }
    var rawColors=BatchArray(a,"colors",32,true);
    if(rawColors.Length==0)throw new ArgumentException("colors must contain 1..32 entries");
    if(stateInfos.Length==0)throw new InvalidOperationException("This SwitchInfo has no GraphStateInfos to recolor");
    if(rawColors.Length>stateInfos.Length)throw new ArgumentException("colors count ("+rawColors.Length+") exceeds available states on this widget ("+stateInfos.Length+")");
    foreach(var rawC in rawColors){
     if(rawC is string){colorSpecs.Add(Tuple.Create(RequireArgbColor(rawC,"colors"),(string)null));}
     else{
      var cd=BatchObject(rawC,"colors");
      string fillC=cd.ContainsKey("fill")&&cd["fill"]!=null?RequireArgbColor(cd["fill"],"colors.fill"):null;
      string borderC=cd.ContainsKey("border")&&cd["border"]!=null?RequireArgbColor(cd["border"],"colors.border"):null;
      if(fillC==null&&borderC==null)throw new ArgumentException("Each colors object must provide fill and/or border");
      colorSpecs.Add(Tuple.Create(fillC,borderC));
     }
    }
   }

   Dictionary<string,object> indSpec=null;string indMode="Bit";uint indAddr=0;Guid? indDev=null;uint? indStation=null;uint? indBit=null;string indDt="UInt16";bool? indNeg=null;
   if(hasIndicator){
    indSpec=BatchObject(a["indicator"],"indicator");
    indMode=indSpec.ContainsKey("mode")&&indSpec["mode"]!=null?S(indSpec,"mode"):"Bit";
    if(indMode!="Bit"&&indMode!="Word")throw new ArgumentException("indicator.mode must be Bit or Word");
    indAddr=Convert.ToUInt32(BatchNumber(indSpec["address"],"indicator.address",0,UInt32.MaxValue,true));
    if(indSpec.ContainsKey("device_id")&&indSpec["device_id"]!=null&&!String.IsNullOrWhiteSpace(Convert.ToString(indSpec["device_id"]))){
     Guid parsed;if(!Guid.TryParse(S(indSpec,"device_id"),out parsed)||parsed==Guid.Empty)throw new ArgumentException("indicator.device_id must be a valid UUID");
     indDev=parsed;
     indStation=(uint?)ModbusRtuInteger(indSpec,"station",1,247);
     if(indAddr<1||indAddr>65536)throw new ArgumentException("Modbus 4X indicator.address must be 1..65536");
     if(indMode=="Bit")indBit=(uint?)ModbusRtuInteger(indSpec,"bit",0,15);
    }
    if(indSpec.ContainsKey("data_type")&&indSpec["data_type"]!=null)indDt=S(indSpec,"data_type");
    if(indSpec.ContainsKey("negative_logic")&&indSpec["negative_logic"]!=null){
     if(!(indSpec["negative_logic"] is bool))throw new ArgumentException("indicator.negative_logic must be boolean");
     indNeg=(bool)indSpec["negative_logic"];
    }
   }

   bool needSwitchGallery=false;
   object chosenGallery=hasColors?ResolveColorableSwitchGallery(graphProp,colorSpecs,out needSwitchGallery):null;
   string resolvedIndKind=null;
   if(hasIndicator){
    if(indMode=="Word")Enum.Parse(Native("Flexem.Studio.Hmi.DataType"),indDt);
    if(indDev.HasValue){
     string indLbl;object indPlcCfg;
     ResolveModbusDevice(indDev.Value,null,out resolvedIndKind,out indLbl,out indPlcCfg);
    }
   }

   var draft=scope as DrawingDraft;
   var owner=draft==null?scope:draft.CommittedView;
   object group=owner==null?null:BeginModelChange(owner,"MCP: switch appearance");
   bool committed=false;
   try{
    if(hasLabels){
     var tag=Member(model,"Tag");
     NativeSet(tag,"UsingType","Tag");
     var langCfg=Member(Member(CurrentProject(),"HMIConfigInfo"),"LanguageConfigInfo");
     var langIds=((IEnumerable)Member(langCfg,"LanguageInfos")).Cast<object>().Select(x=>Convert.ToInt32(Member(x,"SN"))).ToArray();
     if(langIds.Length==0)langIds=new[]{1};
     string hAlign=labelStyle!=null&&labelStyle.ContainsKey("horizontal_alignment")?S(labelStyle,"horizontal_alignment"):"Center";
     string vAlign=labelStyle!=null&&labelStyle.ContainsKey("vertical_alignment")?S(labelStyle,"vertical_alignment"):"Center";
     NativeSet(tag,"HorizontalAlignment",hAlign);
     NativeSet(tag,"VerticalAlignment",vAlign);
     var statuses=(IList)Member(tag,"Statuses");
     statuses.Clear();
     for(int i=0;i<labelTexts.Length;i++){
      var st=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.Tag.TagStatusData"));
      NativeSet(st,"Id",i);
      var langItems=(IList)Member(st,"Items");
      // new TagStatusData() 已按项目语言预建空白条目，须按 LanguageId 原地更新并去重，避免首个空条目遮蔽新文本。
      var byLang=new Dictionary<int,object>();
      var duplicates=new List<object>();
      foreach(var existing in langItems.Cast<object>().ToArray()){
       int lid=Convert.ToInt32(Member(existing,"LanguageId"));
       if(byLang.ContainsKey(lid))duplicates.Add(existing);else byLang[lid]=existing;
      }
      foreach(var dup in duplicates)langItems.Remove(dup);
      foreach(int lid in langIds){
       if(byLang.ContainsKey(lid))continue;
       var langDto=Activator.CreateInstance(Native("Flexem.Studio.Components.Parts.Tag.TagStatusLanguageDto"));
       NativeSet(langDto,"LanguageId",lid);
       NativeSet(langDto,"Text",labelTexts[i]);
       NativeSet(langDto,"HorizontalAlignment",hAlign);
       NativeSet(langDto,"VerticalAlignment",vAlign);
       NativeSet(langDto,"Margin",Activator.CreateInstance(Native("Flexem.Studio.Components.Text.ThicknessDto")));
       var fsDto=Activator.CreateInstance(Native("Flexem.Studio.Font.NewFontWithFontStyleDto"));
       NativeSet(fsDto,"UseFontStyle",false);NativeSet(fsDto,"Font",PageStatic("Flexem.Studio.Font.NewFontDto","Default"));
       NativeSet(langDto,"FontStyleInfo",fsDto);
       NativeSet(langDto,"Version",1);
       var added=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.Tag.TagStatusLanguageData"),new object[]{langDto});
       langItems.Add(added);
      }
      foreach(var langData in langItems.Cast<object>()){
       NativeSet(langData,"Text",labelTexts[i]);
       NativeSet(langData,"HorizontalAlignment",hAlign);
       NativeSet(langData,"VerticalAlignment",vAlign);
       var fs=Member(langData,"FontStyleInfo");
       NativeSet(fs,"UseFontStyle",false);
       var font=Member(fs,"Font");
       if(font==null){
        font=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Font.NewFontData"),new object[]{PageStatic("Flexem.Studio.Font.NewFontDto","Default")});
        NativeSet(fs,"Font",font);
       }
       NativeSet(font,"FontType","Graphic");
       if(labelStyle!=null){
        if(labelStyle.ContainsKey("font_size"))NativeSet(font,"FontSize",Convert.ToDouble(labelStyle["font_size"]));
        if(labelStyle.ContainsKey("color"))NativeSet(font,"FontColor",S(labelStyle,"color"));
        if(labelStyle.ContainsKey("bold"))NativeSet(font,"IsBold",Convert.ToBoolean(labelStyle["bold"]));
        if(labelStyle.ContainsKey("font_name"))NativeSet(font,"FontName",S(labelStyle,"font_name"));
        if(labelStyle.ContainsKey("horizontal_alignment"))NativeSet(font,"Alignment",hAlign);
       }
      }
      statuses.Add(st);
     }
    }
    if(hasColors){
     if(needSwitchGallery&&chosenGallery!=null){
      CallNative(graphProp,"ChangeGallery",chosenGallery);
      NativeSet(graphProp,"UseGraph",true);
     }
     stateInfos=((IEnumerable)Member(graphProp,"GraphStateInfos")).Cast<object>().ToArray();
     for(int i=0;i<colorSpecs.Count;i++){
      var st=stateInfos[i];
      var fill=Member(st,"Fill");
      if(colorSpecs[i].Item1!=null){
       NativeSet(st,"CanChangeFill",true);
       NativeSet(fill,"UseFill",true);
       NativeSet(fill,"FillType","SolidColor");
       NativeSet(fill,"ForegroundFillColor",colorSpecs[i].Item1);
       NativeSet(fill,"BackgroundFillColor",colorSpecs[i].Item1);
      }
      if(colorSpecs[i].Item2!=null){
       NativeSet(st,"CanChangeBorder",true);
       NativeSet(st,"BorderColor",colorSpecs[i].Item2);
      }
     }
     PageStatic("Flexem.Studio.Build.Shapes.GalleryService","ClearGalleryParamCache");
    }
    if(hasIndicator){
     var devices=Member(PageServices(),"DeviceService");
     var indicator=Member(model,"Indicator");
     NativeSet(indicator,"UseIndicator",true);
     var usage=Member(indicator,"Usage");
     if(usage==null){
      usage=Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.Indicator.IndicatorUsage.IndicatorUsageData"),new object[]{devices});
      NativeSet(indicator,"Usage",usage);
     }
     NativeSet(usage,"DisplayType","RegisterMode");
     var regCtrl=Member(usage,"RegisterControl");
     if(indMode=="Bit"){
      NativeSet(regCtrl,"ControlType","BitRegister");
      if(Member(regCtrl,"Bit")==null)NativeSet(regCtrl,"Bit",Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.Indicator.IndicatorBit.IndicatorBitData"),new object[]{devices}));
      var bitModel=Member(regCtrl,"Bit");
      if(indNeg.HasValue)NativeSet(bitModel,"IsNegativeLogic",indNeg.Value);
      var addrHandle=(Dictionary<string,object>)DescribeOwned(Member(bitModel,"Address"),scope);
      if(!indDev.HasValue)ConfigureLocalAddress(Obj("ref",S(addrHandle,"$ref"),"address",indAddr),view);
      else{
       var req=Obj("ref",S(addrHandle,"$ref"),"device_id",indDev.Value.ToString(),"station",indStation.Value,"address",indAddr,"bit",indBit.Value);
       if(resolvedIndKind=="modbus_tcp")ConfigureModbusTcpAddress(req,view);else ConfigureModbusRtuAddress(req,view);
      }
     }else{
      NativeSet(regCtrl,"ControlType","WordRegister");
      if(Member(regCtrl,"Word")==null)NativeSet(regCtrl,"Word",Activator.CreateInstance(Native("Flexem.Studio.Hmi.Models.Components.Parts.Indicator.IndicatorWord.IndicatorWordData"),new object[]{devices}));
      var wordAddr=Member(Member(regCtrl,"Word"),"Address");
      NativeSet(wordAddr,"DataType",indDt);NativeSet(Member(wordAddr,"Raw"),"DataType",indDt);
      var addrHandle=(Dictionary<string,object>)DescribeOwned(wordAddr,scope);
      if(!indDev.HasValue)ConfigureLocalAddress(Obj("ref",S(addrHandle,"$ref"),"address",indAddr),view);
      else{
       var req=Obj("ref",S(addrHandle,"$ref"),"device_id",indDev.Value.ToString(),"station",indStation.Value,"address",indAddr);
       if(resolvedIndKind=="modbus_tcp")ConfigureModbusTcpAddress(req,view);else ConfigureModbusRtuAddress(req,view);
      }
     }
    }
    if(group!=null){CallNative(group,"Commit");committed=true;}
   }catch{if(!committed&&group!=null)CallNative(group,"Abort");throw;}
   if(draft==null&&view!=null){
    var dcProp=view.GetType().GetProperty("DesignContext");
    var ctx=dcProp==null?null:dcProp.GetValue(view,null);
    var gp=TryDesignerService(ctx,"Flexem.Studio.GraphicsDesign.IGraphicsProvider");
    var di=gp==null?null:CallNative(gp,"GetDesignItem",model);
    var fe=di==null?null:Member(di,"View") as FrameworkElement;
    var vm=fe==null?null:fe.DataContext;
    if(vm!=null){
     if(hasLabels){var rt=ToolHook(vm,"RefreshText",0);if(rt!=null)rt.Invoke(vm,null);}
     if(hasColors){
      PageStatic("Flexem.Studio.Build.Shapes.GalleryService","ClearGalleryParamCache");
      var gal=Member(vm,"Gallery");
      if(gal!=null){var rg=ToolHook(gal,"RefreshGalleryParam",0);if(rg!=null)rg.Invoke(gal,null);}
     }
    }
   }
   return Obj("model",DescribeOwned(model,scope),"labels_count",hasLabels?labelTexts.Length:0,"colors_count",hasColors?colorSpecs.Count:0,"indicator_configured",hasIndicator,"native_undo_transaction",group!=null,"persistence","save_project_to_persist");
  }

  static object ConfigureSwitchAppearance(Dictionary<string,object>a,object view){
   var model=Ref(a);var scope=OwningScope(S(a,"ref"));var draft=scope as DrawingDraft;
   if(scope==null||(draft==null&&!Object.ReferenceEquals(scope,view))||(draft!=null&&!Object.ReferenceEquals(draft.Page,Member(view,"Model"))))
    throw new ArgumentException("Switch must belong to the current page or one of its drafts");
   return ConfigureSwitchAppearanceOnModel(a,model,scope,view);
  }

  /// <summary>在一个原生撤销事务内对多个控件批量做对齐、等间距分布、等尺寸或相对平移，先预检全部目标矩形。</summary>
  static object LayoutCanvasGraphics(Dictionary<string,object>a,object view,object page){
   RequireBatchPage(a,page);
   string op=S(a,"layout_op");
   var supported=new[]{"align_left","align_right","align_top","align_bottom","center_h","center_v","distribute_h","distribute_v","same_width","same_height","same_size","offset"};
   if(!supported.Contains(op))throw new ArgumentException("Unsupported layout op: "+op);
   var rawRefs=BatchArray(a,"refs",100,true);
   if(rawRefs.Length==0)throw new ArgumentException("refs must contain 1..100 handles");
   var pageItems=((IEnumerable)Member(page,"Graphicses")).Cast<object>().ToArray();
   var seen=new HashSet<string>(StringComparer.Ordinal);
   var items=new List<object>();var rects=new List<Rect>();
   foreach(var entry in rawRefs){
    var id=entry as string;if(String.IsNullOrWhiteSpace(id)||!seen.Add(id))throw new ArgumentException("Each refs entry must be a unique handle");
    var m=Ref(Obj("ref",id));
    if(!pageItems.Any(x=>Object.ReferenceEquals(x,m)))throw new ArgumentException("Graphic handle is not an element of the active page: "+id);
    if(items.Any(x=>Object.ReferenceEquals(x,m)))throw new ArgumentException("Duplicate resolved graphic in refs: "+id);
    items.Add(m);rects.Add(DrawingBounds(m));
   }
   string anchor=a.ContainsKey("anchor")&&a["anchor"]!=null?S(a,"anchor"):"first";
   if(anchor!="first"&&anchor!="bounds")throw new ArgumentException("anchor must be first or bounds");
   bool hasGap=a.ContainsKey("gap")&&a["gap"]!=null;
   double gapVal=hasGap?BatchNumber(a["gap"],"gap",0,16384,false):0;
   double? explicitW=a.ContainsKey("width")&&a["width"]!=null?(double?)BatchNumber(a["width"],"width",1,16384,false):null;
   double? explicitH=a.ContainsKey("height")&&a["height"]!=null?(double?)BatchNumber(a["height"],"height",1,16384,false):null;
   double dx=a.ContainsKey("dx")&&a["dx"]!=null?BatchNumber(a["dx"],"dx",-16384,16384,false):0;
   double dy=a.ContainsKey("dy")&&a["dy"]!=null?BatchNumber(a["dy"],"dy",-16384,16384,false):0;

   var target=new Rect[rects.Count];
   for(int i=0;i<rects.Count;i++)target[i]=rects[i];
   if(op=="offset"){
    if(!a.ContainsKey("dx")&&!a.ContainsKey("dy"))throw new ArgumentException("offset requires dx and/or dy");
    for(int i=0;i<target.Length;i++)target[i]=new Rect(rects[i].X+dx,rects[i].Y+dy,rects[i].Width,rects[i].Height);
   }else if(op.StartsWith("same_")){
    if(rects.Count<2&&!explicitW.HasValue&&!explicitH.HasValue)throw new ArgumentException(op+" requires at least 2 refs or explicit width/height");
    double w=explicitW??rects[0].Width,h=explicitH??rects[0].Height;
    for(int i=0;i<target.Length;i++){
     double nw=(op=="same_width"||op=="same_size")?w:rects[i].Width;
     double nh=(op=="same_height"||op=="same_size")?h:rects[i].Height;
     target[i]=new Rect(rects[i].X,rects[i].Y,nw,nh);
    }
   }else if(op=="distribute_h"||op=="distribute_v"){
    if(rects.Count<(hasGap?2:3))throw new ArgumentException(op+" requires "+(hasGap?"at least 2 refs when gap is set":"at least 3 refs"));
    bool horiz=op=="distribute_h";
    var order=Enumerable.Range(0,rects.Count).OrderBy(i=>horiz?rects[i].X:rects[i].Y).ToArray();
    if(hasGap){
     double cur=horiz?rects[order[0]].X:rects[order[0]].Y;
     foreach(int idx in order){
      target[idx]=horiz?new Rect(cur,rects[idx].Y,rects[idx].Width,rects[idx].Height):new Rect(rects[idx].X,cur,rects[idx].Width,rects[idx].Height);
      cur+=(horiz?rects[idx].Width:rects[idx].Height)+gapVal;
     }
    }else{
     double minStart=rects.Min(r=>horiz?r.Left:r.Top),maxEnd=rects.Max(r=>horiz?r.Right:r.Bottom);
     double sumSize=order.Sum(i=>horiz?rects[i].Width:rects[i].Height);
     double step=(maxEnd-minStart-sumSize)/(order.Length-1);
     if(step<0)throw new ArgumentException("Widgets are too large to evenly distribute within their span");
     double cur=minStart;
     foreach(int idx in order){
      target[idx]=horiz?new Rect(cur,rects[idx].Y,rects[idx].Width,rects[idx].Height):new Rect(rects[idx].X,cur,rects[idx].Width,rects[idx].Height);
      cur+=(horiz?rects[idx].Width:rects[idx].Height)+step;
     }
    }
   }else{
    if(rects.Count<2)throw new ArgumentException(op+" requires at least 2 refs");
    double refVal=0;
    if(op=="align_left")refVal=anchor=="bounds"?rects.Min(r=>r.Left):rects[0].Left;
    else if(op=="align_right")refVal=anchor=="bounds"?rects.Max(r=>r.Right):rects[0].Right;
    else if(op=="align_top")refVal=anchor=="bounds"?rects.Min(r=>r.Top):rects[0].Top;
    else if(op=="align_bottom")refVal=anchor=="bounds"?rects.Max(r=>r.Bottom):rects[0].Bottom;
    else if(op=="center_h")refVal=anchor=="bounds"?(rects.Min(r=>r.Left)+rects.Max(r=>r.Right))/2.0:(rects[0].Left+rects[0].Width/2.0);
    else if(op=="center_v")refVal=anchor=="bounds"?(rects.Min(r=>r.Top)+rects.Max(r=>r.Bottom))/2.0:(rects[0].Top+rects[0].Height/2.0);
    for(int i=0;i<rects.Count;i++){
     var r=rects[i];
     if(op=="align_left")target[i]=new Rect(refVal,r.Y,r.Width,r.Height);
     else if(op=="align_right")target[i]=new Rect(refVal-r.Width,r.Y,r.Width,r.Height);
     else if(op=="align_top")target[i]=new Rect(r.X,refVal,r.Width,r.Height);
     else if(op=="align_bottom")target[i]=new Rect(r.X,refVal-r.Height,r.Width,r.Height);
     else if(op=="center_h")target[i]=new Rect(refVal-r.Width/2.0,r.Y,r.Width,r.Height);
     else if(op=="center_v")target[i]=new Rect(r.X,refVal-r.Height/2.0,r.Width,r.Height);
    }
   }
   for(int i=0;i<target.Length;i++){
    var t=target[i];
    if(t.X<0||t.Y<0||t.Width<1||t.Height<1||t.X>16384||t.Y>16384||t.Width>16384||t.Height>16384)
     throw new ArgumentException("Computed layout puts widget #"+i+" out of valid bounds (0..16384)");
   }
   var group=BeginModelChange(view,"MCP: layout ("+op+")");
   try{
    for(int i=0;i<items.Count;i++)SetDrawingBounds(items[i],target[i]);
    CallNative(group,"Commit");
   }catch(Exception error){
    try{CallNative(group,"Abort");}catch(Exception rollback){throw new AggregateException("Layout operation and rollback failed",error,rollback);}
    throw;
   }
   var updated=items.Select((m,i)=>Obj("name",Convert.ToString(Member(m,"Comment")),"bounds",BoundsResult(DrawingBounds(m)))).ToArray();
   return Obj("layout_op",op,"count",updated.Length,"updated",updated,"page_uuid",PageUuid(page).ToString(),"dirty",Member(view,"IsDirty"),"native_undo_transaction",true,"persistence","save_project_to_persist");
  }

  /// <summary>直接基于内存中已有原生控件深拷贝生成 1..20 个副本并等距平铺，在一个设计器撤销事务中插入。</summary>
  static object DuplicateCanvasGraphic(Dictionary<string,object>a,object view,object page,object context){
   RequireBasicPage(page);RequireBatchPage(a,page);
   var source=Ref(a);
   if(source.GetType().FullName=="Flexem.Studio.GraphicsDesign.GroupGraphicInfo")
    throw new NotSupportedException("Group duplication is not supported; duplicate non-group widgets");
   var existing=((IEnumerable)Member(page,"Graphicses")).Cast<object>().ToArray();
   if(!existing.Any(x=>Object.ReferenceEquals(x,source)))throw new ArgumentException("Source graphic handle is not on the active page canvas");
   int count=a.ContainsKey("count")?(int)BatchNumber(a["count"],"count",1,20,true):1;
   double dx=a.ContainsKey("dx")?BatchNumber(a["dx"],"dx",-16384,16384,false):0;
   double dy=a.ContainsKey("dy")?BatchNumber(a["dy"],"dy",-16384,16384,false):0;
   var usedNames=new HashSet<string>(existing.Select(x=>Convert.ToString(Member(x,"Comment"))??""),StringComparer.Ordinal);
   var names=new string[count];
   if(a.ContainsKey("names")&&a["names"]!=null){
    var rawNames=BatchArray(a,"names",20,true);
    if(rawNames.Length!=count)throw new ArgumentException("names length ("+rawNames.Length+") must match count ("+count+")");
    for(int i=0;i<count;i++){
     var nm=rawNames[i] as string;
     if(String.IsNullOrWhiteSpace(nm)||nm.Length>200||nm.Any(Char.IsControl))throw new ArgumentException("Each names entry must be a non-empty string <= 200 chars");
     if(!usedNames.Add(nm))throw new ArgumentException("Duplicate or existing widget name: "+nm);
     names[i]=nm;
    }
   }else{
    string prefix=a.ContainsKey("name_prefix")&&a["name_prefix"]!=null?BatchString(a,"name_prefix",180):((Convert.ToString(Member(source,"Comment"))??"widget")+"_copy");
    for(int i=0;i<count;i++){
     string candidate=count==1&&!a.ContainsKey("name_prefix")?prefix:(prefix+(i+1));
     while(!usedNames.Add(candidate))candidate+="_";
     names[i]=candidate;
    }
   }
   var srcBounds=DrawingBounds(source);
   var boundsList=new Rect[count];
   for(int i=0;i<count;i++){
    var r=new Rect(srcBounds.X+dx*(i+1),srcBounds.Y+dy*(i+1),srcBounds.Width,srcBounds.Height);
    if(r.X<0||r.Y<0||r.Width<1||r.Height<1||r.X>16384||r.Y>16384||r.Width>16384||r.Height>16384)
     throw new ArgumentException("Copy #"+(i+1)+" target bounds are outside 0..16384");
    boundsList[i]=r;
   }
   var cloneable=source as ICloneable;
   if(cloneable==null)throw new InvalidOperationException("Source graphic does not implement ICloneable: "+source.GetType().FullName);
   var clones=new List<BatchWidget>();
   var project=Member(Resolve("Flexem.Studio.Hmi.Project.IHmiProjectService"),"CurrentProject");
   object group=null,placement=null;bool placementCommitted=false,groupCommitted=false;
   try{
    var usedUuids=new HashSet<Guid>(existing.Select(x=>(Guid)Member(x,"UniqueId")));
    for(int i=0;i<count;i++){
     var copy=cloneable.Clone();
     if(copy==null||copy.GetType()!=source.GetType())throw new InvalidOperationException("Native Clone returned incompatible object");
     Guid uid=(Guid)Member(copy,"UniqueId");
     if(uid==Guid.Empty||!usedUuids.Add(uid)){uid=Guid.NewGuid();NativeSet(copy,"UniqueId",uid);usedUuids.Add(uid);}
     if(!(bool)Member(copy,"IsReferenced"))CallNative(copy,"EnableReference",project);
     SetDrawingName(copy,names[i]);
     SetDrawingBounds(copy,boundsList[i]);
     clones.Add(new BatchWidget{Name=names[i],Requested=boundsList[i],Draft=new DrawingDraft{Model=copy,Page=page}});
    }
    AllocateBatchComponentIds(clones,context);
    var root=Member(context,"RootItem");group=CallNative(root,"OpenGroup","MCP: duplicate "+count+" widgets");
    var extensions=Member(Member(context,"Services"),"ExtensionManager");
    var componentService=DesignerService(context,"ICSharpCode.WpfDesign.IComponentService");
    var registry=DesignerService(context,"Flexem.Studio.GraphicsDesign.IRootGraphicRegistry");
    var items=Array.CreateInstance(Native("ICSharpCode.WpfDesign.DesignItem"),count);
    for(int i=0;i<count;i++){
     var w=clones[i];var vt=(Type)Member(w.Draft.Model,"ViewType");
     w.Component=CallNative(extensions,"CreateInstanceWithCustomInstanceFactory",vt,null);
     w.Item=CallNative(componentService,"RegisterComponentForDesigner",w.Component);items.SetValue(w.Item,i);
     CallNative(extensions,"ApplyDefaultInitializers",w.Item);InitializeBatchView(context,w.Component,vt);
     CallNative(registry,"RegisterRootGraphic",w.Draft.Model,w.Item);
     SetDrawingBounds(w.Draft.Model,w.Requested);
    }
    var addItem=Native("ICSharpCode.WpfDesign.PlacementType").GetField("AddItem").GetValue(null);
    placement=Native("ICSharpCode.WpfDesign.PlacementOperation").GetMethod("TryStartInsertNewComponents").Invoke(null,new object[]{root,items,boundsList,addItem});
    if(placement==null)throw new InvalidOperationException("Native designer rejected duplicate insertion");
    CallNative(placement,"Commit");placementCommitted=true;
    var actual=((IEnumerable)Member(page,"Graphicses")).Cast<object>().ToArray();
    var created=new List<Dictionary<string,object>>();
    foreach(var w in clones){
     var m=w.Draft.Model;
     created.Add(Obj("model",DescribeOwned(m,view),"name",w.Name,"uuid",Convert.ToString(Member(m,"UniqueId")),"bounds",BoundsResult(DrawingBounds(m)),"index",Array.FindIndex(actual,x=>Object.ReferenceEquals(x,m))));
     w.Draft.CommittedView=view;
    }
    CallNative(group,"Commit");groupCommitted=true;
    return Obj("page_uuid",PageUuid(page).ToString(),"count",created.Count,"created",created.ToArray(),"dirty",Member(view,"IsDirty"),"native_undo_transaction",true,"persistence","save_project_to_persist");
   }catch(Exception error){
    var failures=new List<Exception>{error};
    if(placement!=null&&!placementCommitted)try{if(!(bool)Member(placement,"IsAborted")&&!(bool)Member(placement,"IsCommitted"))CallNative(placement,"Abort");}catch(Exception rb){failures.Add(rb);}
    if(group!=null&&!groupCommitted)try{CallNative(group,"Abort");}catch(Exception rb){failures.Add(rb);}
    foreach(var w in clones)try{bool att=((IEnumerable)Member(page,"Graphicses")).Cast<object>().Any(x=>Object.ReferenceEquals(x,w.Draft.Model));if(!att&&(bool)Member(w.Draft.Model,"IsReferenced"))CallNative(w.Draft.Model,"DisableReference");}catch(Exception cl){failures.Add(cl);}
    if(failures.Count>1)throw new AggregateException("Duplicate failed and rollback was incomplete",failures);
    throw;
   }
  }

  /// <summary>在一个原生撤销事务中原子删除当前页的 1..100 个已提交控件；先全量校验再删除。</summary>
  static object RemoveCanvasGraphics(Dictionary<string,object>a,object view,object page){
   RequireBatchPage(a,page);
   var rawRefs=BatchArray(a,"refs",100,true);
   if(rawRefs.Length==0)throw new ArgumentException("refs must contain 1..100 entries");
   var collection=Member(page,"Graphicses");
   var before=((IEnumerable)collection).Cast<object>().ToArray();
   var seenRefs=new HashSet<string>(StringComparer.Ordinal);
   var targets=new List<Tuple<object,int>>();
   foreach(var entry in rawRefs){
    var id=entry as string;
    if(String.IsNullOrWhiteSpace(id))throw new ArgumentException("Each refs entry must be a non-empty model reference string");
    if(!seenRefs.Add(id))throw new ArgumentException("Duplicate model reference in refs: "+id);
    var item=Ref(Obj("ref",id));
    int index=Array.FindIndex(before,x=>Object.ReferenceEquals(x,item));
    if(index<0)throw new ArgumentException("Graphic handle is not an element of the active page canvas: "+id);
    if(targets.Any(t=>Object.ReferenceEquals(t.Item1,item)))throw new ArgumentException("Duplicate resolved graphic in refs: "+id);
    targets.Add(Tuple.Create(item,index));
   }
   var targetSet=new HashSet<object>(targets.Select(t=>t.Item1),new ModelReferenceComparer());
   var expected=before.Where(x=>!targetSet.Contains(x)).ToArray();
   DeleteCanvasGraphicsNative(view,page,targets.Select(t=>t.Item1).ToArray(),expected,"MCP: remove "+targets.Count+" canvas graphics");
   var removed=targets.Select(t=>Obj("index",t.Item2,"graphic_type",t.Item1.GetType().FullName,"comment",Convert.ToString(Member(t.Item1,"Comment")))).ToArray();
   return Obj("removed_count",removed.Length,"removed",removed,"remaining_count",expected.Length,"page_uuid",PageUuid(page).ToString(),
    "dirty",Member(view,"IsDirty"),"native_undo_transaction",true,"persistence","save_project_to_persist","runtime","not_executed");
  }

  // 只在 UI 线程访问。逐程序集复用类型表，后加载的插件可立即被枚举。
  static readonly Dictionary<Assembly,Type[]> drawingToolTypes=new Dictionary<Assembly,Type[]>();
  static Type[] DrawingToolsIn(Assembly assembly){
   Type[] types;if(drawingToolTypes.TryGetValue(assembly,out types))return types;
   var name=assembly.GetName().Name;
   if(!name.StartsWith("Flexem.")&&!name.StartsWith("FStudio."))return drawingToolTypes[assembly]=Type.EmptyTypes;
   bool cacheable=!assembly.IsDynamic;
   try{types=assembly.GetTypes();}
   catch(ReflectionTypeLoadException e){types=e.Types;cacheable=false;}
   var tools=types.Where(t=>t!=null&&t.Namespace=="Flexem.Studio.GraphicsDesigner.Tools"&&t.IsPublic&&!t.IsAbstract&&
    !t.ContainsGenericParameters&&t.Name.EndsWith("Tool")&&t.GetConstructor(Type.EmptyTypes)!=null).ToArray();
   if(cacheable)drawingToolTypes[assembly]=tools;
   return tools;
  }
  /// <summary>列出当前进程已加载的原生绘图工具、公开标量工具属性与验证基线状态。</summary>
  static object ListDrawingTools(Dictionary<string,object>a){
   string query=a.ContainsKey("query")&&a["query"] is string?((string)a["query"]).Trim():"";
   var rejected=new HashSet<string>(new[]{"CameraTool","DataTransmissionTool","PipeTool","SliderTool","StopWatchTool","StreamingMediaTool","TimePieceTool","TimerTool"},StringComparer.Ordinal);
   var list=new List<Dictionary<string,object>>();
   foreach(var assembly in AppDomain.CurrentDomain.GetAssemblies()){
    foreach(var t in DrawingToolsIn(assembly)){
     if(query.Length>0&&t.Name.IndexOf(query,StringComparison.OrdinalIgnoreCase)<0&&t.FullName.IndexOf(query,StringComparison.OrdinalIgnoreCase)<0)continue;
     string status=t.Name=="WindowSelectorTool"?"guarded_unsupported":t.Name=="WebCameraTool"?"not_passed":rejected.Contains(t.Name)?"compiler_rejected":"supported";
     var props=t.GetProperties(BindingFlags.Public|BindingFlags.Instance)
      .Where(p=>p.GetSetMethod()!=null&&p.GetIndexParameters().Length==0&&Scalar(p.PropertyType))
      .OrderBy(p=>p.Name,StringComparer.Ordinal)
      .Select(p=>{
       var ut=Nullable.GetUnderlyingType(p.PropertyType)??p.PropertyType;
       return Obj("name",p.Name,"type",ut.Name,"enum_values",ut.IsEnum?Enum.GetNames(ut):null);
      }).ToArray();
     list.Add(Obj("name",t.Name,"full_name",t.FullName,"status",status,"tool_properties",props));
    }
   }
   list.Sort((x,y)=>StringComparer.Ordinal.Compare(S(x,"name"),S(y,"name")));
   return Obj("tools",list.ToArray(),"count",list.Count,"source","live_host");
  }
  /// <summary>在当前原生页面管理绘图草稿和画布修改；插入使用设计器事务，失败时回滚。</summary>
  /// <param name="a">已校验的操作名称、模型句柄、工具参数或插入边界。</param>
  /// <returns>草稿句柄或实际操作结果；修改后的画布需另行保存项目。</returns>
  /// <exception cref="InvalidOperationException">页面、草稿或原生模板状态不满足操作条件。</exception>
  static object DrawingOperation(Dictionary<string,object>a){
   var op=S(a,"op");var view=DesignerView();var page=Member(view,"Model");var context=Member(view,"DesignContext");
   if(op=="drawing_snapshot")return DrawingSnapshot(a,view,page);
   if(op=="drawing_create_many")return DrawingCreateMany(a,view,page,context);
   if(op=="drawing_show_canvas")return ShowCanvasWithoutActivation();
   if(op=="drawing_state")return Obj("project",ProjectFile(),"page",DescribeOwned(page,view),"graphics",DescribeOwned(Member(page,"Graphicses"),view),"view",Describe(view),"dirty",Member(view,"IsDirty"),"draft_count",drawingDrafts.Count,"drafts",drawingDrafts.Select(d=>Obj("draft_id",d.Key,"model",Describe(d.Value.Model))).ToArray(),"execution_mode","background_with_live_canvas");
   if(op=="drawing_configure_bit_switch")return ConfigureBitSwitch(a,view);
   if(op=="drawing_configure_window_switch")return ConfigureWindowSwitch(a,view);
   if(op=="drawing_configure_word_switch")return ConfigureWordSwitch(a,view);
   if(op=="drawing_configure_switch_appearance")return ConfigureSwitchAppearance(a,view);
   if(op=="drawing_configure_local_address")return ConfigureLocalAddress(a,view);
   if(op=="drawing_configure_modbus_rtu_address")return ConfigureModbusRtuAddress(a,view);
   if(op=="drawing_configure_modbus_tcp_address")return ConfigureModbusTcpAddress(a,view);
   if(op=="drawing_configure_numeric_zoom")return ConfigureNumericZoom(a,view);
   if(op=="drawing_configure_numeric_limits")return ConfigureNumericLimits(a,view);
   if(op=="drawing_configure_trend")return ConfigureTrendSampling(a,view);
   if(op=="drawing_remove_graphic")return RemoveCanvasGraphic(a,view,page);
   if(op=="drawing_remove_many")return RemoveCanvasGraphics(a,view,page);
   if(op=="drawing_reorder_graphic")return ReorderCanvasGraphic(a,view,page);
   if(op=="drawing_layout_graphics")return LayoutCanvasGraphics(a,view,page);
   if(op=="drawing_duplicate_graphic")return DuplicateCanvasGraphic(a,view,page,context);
   if(op=="drawing_prepare"){
    var createdDraft=CreateDrawingDraft(a,page,context);
    var id=Guid.NewGuid().ToString("N");drawingDrafts[id]=createdDraft;
    return Obj("draft_id",id,"model",DescribeOwned(createdDraft.Model,createdDraft),"view_model",DescribeOwned(createdDraft.ViewModel,createdDraft),"tool",Describe(createdDraft.Tool),"canvas_changed",false);
   }
   DrawingDraft draft;string draftId=S(a,"draft_id");if(!drawingDrafts.TryGetValue(draftId,out draft))throw new ArgumentException("Unknown or expired drawing draft");
   if(!Object.ReferenceEquals(draft.Page,page))throw new InvalidOperationException("Draft belongs to a different page; reopen its original page");
   // 插入失败的原生回滚可能已释放引用；仅释放仍有效的引用，确保失败草稿也能清理。
   if(op=="drawing_discard"){if((bool)Member(draft.Model,"IsReferenced"))CallNative(draft.Model,"DisableReference");drawingDrafts.Remove(draftId);ClearScopeHandles(draft);return Obj("discarded",true,"canvas_changed",false);}
   if(op!="drawing_commit")throw new ArgumentException("Unknown drawing operation");
   // 草稿可能早于其他创建请求，同类型编号在正式登记前重新核对，避免旧草稿与新批次编号相撞。
   AllocateBatchComponentIds(new List<BatchWidget>{new BatchWidget{Draft=draft}},context);
   var position=Member(draft.Model,"Position");
   foreach(var p in new[]{"X","Y","Width","Height"}){double value=Convert.ToDouble(a[p.ToLowerInvariant()]);if(Double.IsNaN(value)||Double.IsInfinity(value)||value<0||(p=="Width"||p=="Height")&&value==0)throw new ArgumentException("Invalid widget bounds");NativeSet(position,p,value);}
   // Modern components derive their display name from type/id. Comment is their
   // public, persisted user label; never write a protected name field directly.
   NativeSet(draft.Model,"Comment",S(a,"name"));
   var setName=draft.Model.GetType().GetMethod("SetDisplayName",new Type[]{typeof(string)});
   if(setName!=null)setName.Invoke(draft.Model,new object[]{S(a,"name")});
   var extensionManager=Member(Member(context,"Services"),"ExtensionManager");
   var viewType=(Type)Member(draft.Model,"ViewType");var component=CallNative(extensionManager,"CreateInstanceWithCustomInstanceFactory",viewType,null);
   var item=CallNative(DesignerService(context,"ICSharpCode.WpfDesign.IComponentService"),"RegisterComponentForDesigner",component);
   var group=CallNative(item,"OpenGroup","MCP: "+S(a,"name"));object placement=null;Dictionary<string,object> committedResult=null;
   try{
    CallNative(extensionManager,"ApplyDefaultInitializers",item);
    // Sliding 的绑定器立即访问模板子控件；原生鼠标绘制会先应用模板，后台创建也必须完成此步骤。
    if(viewType.FullName=="Flexem.Studio.GraphicsDesigner.Presentation.Shapes.Sliding"){
     var element=(FrameworkElement)component;
     // 尚未插入视觉树的控件无法继承页面资源，先从当前原生画布解析同类型样式。
     var canvas=Member(Member(context,"RootItem"),"View") as FrameworkElement;
     if(element.Style==null&&canvas!=null)element.Style=canvas.TryFindResource(viewType) as Style;
     element.ApplyTemplate();
     if(new[]{"BackgroundGalleryViewer","SliderGalleryViewer","Scale"}.Any(name=>Member(component,name)==null))
      throw new InvalidOperationException("Native Sliding view template did not initialize its required parts");
    }
    var registry=DesignerService(context,"Flexem.Studio.GraphicsDesign.IRootGraphicRegistry");
    CallNative(registry,"RegisterRootGraphic",draft.Model,item);
    var root=Member(context,"RootItem");var items=Array.CreateInstance(Native("ICSharpCode.WpfDesign.DesignItem"),1);items.SetValue(item,0);
    var rect=new Rect(Convert.ToDouble(a["x"]),Convert.ToDouble(a["y"]),Convert.ToDouble(a["width"]),Convert.ToDouble(a["height"]));
    var addItem=Native("ICSharpCode.WpfDesign.PlacementType").GetField("AddItem").GetValue(null);
    placement=Native("ICSharpCode.WpfDesign.PlacementOperation").GetMethod("TryStartInsertNewComponents").Invoke(null,new object[]{root,items,new Rect[]{rect},addItem});
    if(placement==null)throw new InvalidOperationException("Native designer rejected the insertion bounds");
    CallNative(placement,"Commit");
    // 在仍可回滚时完成句柄分配与原生回读，避免创建成功后因句柄上限或 getter 报错而返回失败。
    committedResult=Obj("draft_id",draftId,"model",DescribeOwned(draft.Model,draft),"design_item",DescribeOwned(item,draft),"name",S(a,"name"),"name_storage","native_Comment","display_name",Member(draft.Model,"DisplayName"),"canvas_changed",true,"dirty",null,"project",ProjectFile());
    CallNative(group,"Commit");
   }catch(Exception error){
    // placement.Commit 之后组提交仍可能失败；已完成的 placement 不能再次 Abort，否则会掩盖首错并跳过外层回滚。
    var failures=new List<Exception>{error};
    if(placement!=null)try{if(!(bool)Member(placement,"IsCommitted")&&!(bool)Member(placement,"IsAborted"))CallNative(placement,"Abort");}catch(Exception rollback){failures.Add(rollback);}
    try{CallNative(group,"Abort");}catch(Exception rollback){failures.Add(rollback);}
    if(failures.Count>1)throw new AggregateException("Native insertion failed and rollback was incomplete",failures);
    throw;
   }
   // 不选择或定位控件；画布通过原生绑定更新，不打开属性窗口或抢占焦点。
   draft.CommittedView=view;
   drawingDrafts.Remove(draftId);
   foreach(var id in refViews.Where(x=>Object.ReferenceEquals(x.Value,draft)).Select(x=>x.Key).ToArray())refViews[id]=view;
   try{committedResult["dirty"]=Member(view,"IsDirty");}
   catch(Exception diagnostic){committedResult["warnings"]=new[]{"创建已提交，但未能读取页面修改状态："+diagnostic.Message};}
   return committedResult;
  }
 }
}
