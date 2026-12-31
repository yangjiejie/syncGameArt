using Avalonia.VisualTree;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Templates;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using Avalonia.Threading;
using System.Diagnostics;

namespace Mygit;

public sealed partial class MainWindow : Window
{
    readonly Engine engine = new(AppContext.BaseDirectory);
    readonly List<string> buildLog=[], remoteLog=[];
    List<string> Messages=>page==Page.Remote?remoteLog:buildLog;
    Scan? scan;
    Snapshot? state;
    Result? preview;
    Config? previewSettings;
    Mode previewMode;
    List<Row> shown=[];
    CancellationTokenSource? refreshToken, task;
    enum Page { Build, Remote, History }
    enum Tab { Ignored, Kept, Preview, Log }
    Page page;
    Tab tab;
    bool updating, ready;
    string[] Includes()=>Rules.Entries(Include.Text??"").Select(s=>s.Trim('/'))
        .Where(s=>s.Length>0).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();

    public MainWindow()
    {
        InitializeComponent();
        if(Screens.Primary is {} screen)
        {
            var area=screen.WorkingArea;
            Width=Math.Clamp(area.Width/screen.Scaling-20,MinWidth,Width);
            Height=Math.Clamp(area.Height/screen.Scaling-48,MinHeight,Height);
        }
        Rows.ItemTemplate=new FuncDataTemplate<Row>((row,_)=>row==null?null:TableRow(row));
        HistoryRows.ItemTemplate=new FuncDataTemplate<HistoryRow>((row,_)=>row==null?null:HistoryItem(row));
        Rows.SelectionChanged+=(_,_)=>Selection();
        Rows.KeyDown+=async (_,e)=>{
            if(e.Key==Key.C && e.KeyModifiers.HasFlag(KeyModifiers.Control))
            {
                e.Handled=true;
                await CopyText(true);
            }
        };
        Rows.AddHandler(InputElement.PointerPressedEvent,OnRightClick,Avalonia.Interactivity.RoutingStrategies.Tunnel);
        BuildNav.Click+=(_,_)=>Navigate(Page.Build);
        RemoteNav.Click+=(_,_)=>Navigate(Page.Remote);
        HistoryNav.Click+=(_,_)=>Navigate(Page.History);
        Browse.Click+=async (_,_)=>await Choose(false);
        OpenFolder.Click+=(_,_)=>Try(engine.OpenOutput);
        Settings.Click+=(_,_)=>{
            Options.IsVisible=!Options.IsVisible;
            Settings.Classes.Set("active",Options.IsVisible);
        };
        SaveSettings.Click+=(_,_)=>Try(()=>{
            var cfg=engine.LoadConfig();
            var current=Inputs();
            engine.SaveConfig(cfg with { Extra=current.Extra,Include=current.Include,Workers=current.Workers });
            Settings.Classes.Set("active",false);
            Options.IsVisible=false;
            ShowStatus("已保存规则与线程数");
            Reload();
        });
        Source.TextChanged+=(_,_)=>SettingsChanged();
        Include.TextChanged+=(_,_)=>SettingsChanged();
        Extra.TextChanged+=(_,_)=>SettingsChanged();
        Target.TextChanged+=(_,_)=>{if(ready && page==Page.Remote) Reload(300);};
        BaseBtn.Click+=async (_,_)=>await Make(Mode.Base,false);
        FullBtn.Click+=async (_,_)=>await Make(Mode.Full,false);
        DeltaBtn.Click+=async (_,_)=>await Make(Mode.Incremental,false);
        PreviewFull.Click+=async (_,_)=>await Make(Mode.Full,true);
        PreviewDelta.Click+=async (_,_)=>await Make(Mode.Incremental,true);
        RunPreview.Click+=async (_,_)=>{
            if(previewSettings!=Inputs()) { ShowStatus("设置已变动，请重新预览",true);return; }
            await Make(previewMode,false);
        };
        Undo.Click+=async (_,_)=>{
            if(await Confirm("撤销上次制作","将恢复制作前的版本和快照。输出目录不变，重新制作后再同步。","撤销制作"))
                await Execute("撤销制作",_=>engine.UndoMake());
        };
        Clean.Click+=async (_,_)=>{
            if(await Confirm("清理输出","将移除输出目录内的所有文件，包括待删除清单。已保存的版本和快照会保留。\n\n"+engine.Output,"清理输出"))
                await Execute("清理输出",_=>engine.Clean());
        };
        ApplyBtn.Click+=async (_,_)=>await Apply(false);
        UndoRemote.Click+=async (_,_)=>await Apply(true);
        IgnoredTab.Click+=(_,_)=>Switch(Tab.Ignored);
        KeepTab.Click+=(_,_)=>Switch(Tab.Kept);
        ChangesTab.Click+=(_,_)=>Switch(Tab.Preview);
        LogTab.Click+=(_,_)=>Switch(Tab.Log);
        Search.TextChanged+=(_,_)=>FilterRows();
        Filter.SelectionChanged+=(_,_)=>FilterRows();
        Copy.Click+=async (_,_)=>await CopyText(false);
        Refresh.Click+=(_,_)=>Reload();
        RefreshHistory.Click+=(_,_)=>Reload();
        ParentBtn.Click+=(_,_)=>{if(ParentOfSelection() is {} path)Edit([path],false);};
        KeepBtn.Click+=(_,_)=>Edit(Selected(),false);
        AddKeep.Click+=async (_,_)=>await Choose(true);
        RemoveKeep.Click+=(_,_)=>Edit(Selected(),true);
        ClearLog.Click+=(_,_)=>{Messages.Clear();LogView.Text="";};
        Cancel.Click+=(_,_)=>{task?.Cancel(); Cancel.IsEnabled=false; ShowStatus("正在取消，请稍候");};
        KeyDown+=(_,e)=>{if(e.Key==Key.F5 && task==null)Reload();};
        Closing+=(_,e)=>{
            if (task!=null) { e.Cancel=true; ShowStatus("操作尚未结束，请先取消或等待完成",true); }
            else {ready=false; refreshToken?.Cancel();}
        };
        Opened+=(_,_)=>{
            Try(()=>{
                var cfg=engine.LoadConfig();
                Source.Text=cfg.Source; Target.Text=cfg.Target;
                Include.Text=cfg.Include;Extra.Text=cfg.Extra;Workers.Value=Math.Clamp(cfg.Workers,1,64);
            });
            ready=true;
            Navigate(Page.Build);
#if MYGIT_CHECKS
            WindowChecks();
#endif
        };
    }

    Config Inputs()=>new() {Source=(Source.Text??"").Trim(),Target=(Target.Text??"").Trim(),
        Include=Include.Text??"",Extra=Extra.Text??"",Workers=Math.Clamp((int)(Workers.Value??24),1,64)};

    void Try(Action action)
    {
        try { action(); } catch(Exception e) { ShowStatus(e.Message,true);Log(e.Message); }
    }
    void ShowStatus(string text,bool error=false)
    {
        Status.Text=text;
        ToolTip.SetTip(Status,text);
        Signal.Fill=Brush.Parse(error?"#DC4A55":task!=null?"#275FE7":"#00A67A");
        Status.Foreground=Brush.Parse(error?"#B13844":"#50617A");
    }
    void Log(string message)
    {
        var messages=Messages;
        messages.Add($"{DateTime.Now:HH:mm:ss}   {message}");
        if (messages.Count>500) messages.RemoveAt(0);
        LogView.Text=string.Join(Environment.NewLine,messages);
        LogView.CaretIndex=LogView.Text.Length;
    }

    async Task<string?> Pick(string title,string start)
    {
        var folders=await StorageProvider.OpenFolderPickerAsync(new FolderPickerOpenOptions{
            Title=title,AllowMultiple=false,
            SuggestedStartLocation=Directory.Exists(start)?await StorageProvider.TryGetFolderFromPathAsync(start):null});
        return folders.FirstOrDefault()?.TryGetLocalPath();
    }
    async Task Choose(bool keep)
    {
        try
        {
            string old=page==Page.Remote?Inputs().Target:Inputs().Source;
            var path=await Pick(keep?"选择要保留的文件夹":"选择 Unity 工程目录",old);
            if(path==null)return;
            if(keep)
            {
                if(!Disk.Inside(path,old)||Disk.Same(path,old))throw new IOException("请选择当前工程内的子文件夹");
                Edit([Path.GetRelativePath(old,path)],false);
            }
            else if(page==Page.Remote)Target.Text=path;
            else Source.Text=path;
        }
        catch(Exception e) { ShowStatus(e.Message,true); }
    }

    void SettingsChanged()
    {
        if(!ready||task!=null)return;
        preview=null;
        previewSettings=null;
        Reload(300);
    }
    void Navigate(Page next)
    {
        if(next!=page)ShowStatus("就绪");
        page=next;
        bool build=page==Page.Build, remote=page==Page.Remote;
        BuildNav.Classes.Set("active",build);RemoteNav.Classes.Set("active",remote);
        HistoryNav.Classes.Set("active",page==Page.History);
        Source.IsVisible=!remote;Target.IsVisible=remote;
        PathLabel.Text=remote?"目标工程":"工程目录";
        Stats.IsVisible=!remote;
        Settings.IsVisible=build;
        Options.IsVisible=build && Settings.Classes.Contains("active");
        Cards.IsVisible=build;
        ApplyCard.IsVisible=remote;
        HistoryPanel.IsVisible=page==Page.History;
        Details.IsVisible=build||remote;
        FooterActions.IsVisible=build && task==null;
        IgnoredTab.IsVisible=KeepTab.IsVisible=ChangesTab.IsVisible=build;
        LogView.Text=string.Join(Environment.NewLine,Messages);
        LogView.Watermark=remote?"应用或撤销后，这里会显示操作记录。":"制作或预览后，这里会显示操作记录。";
        if(remote) Switch(Tab.Log);
        else if(build) Switch(Tab.Ignored);
        Reload();
    }

    async void Reload(int delay=0)
    {
        if(!ready||task!=null)return;
        refreshToken?.Cancel();
        var cancel=refreshToken=new();
        var token=cancel.Token;
        var cfg=Inputs();
        var current=page;
        try
        {
            if(delay>0)await Task.Delay(delay,token);
            if(current==Page.Remote)
            {
                ApplyBtn.IsEnabled=UndoRemote.IsEnabled=false;
                var data=await Task.Run(engine.OutputInfo,token);
                if(token.IsCancellationRequested)return;
                OutputStats.Text=$"写入 {data.Files:N0} 个文件    删除列表 {data.Deleted:N0} 项    共 {Disk.Pretty(data.Size)}";
                ApplyBtn.IsEnabled=data.Files+data.Deleted>0;
                UndoRemote.IsEnabled=engine.RestoreTarget()!=null;
                Summary.Text="应用前自动备份目标文件。请先将完整的输出目录放到本工具旁。";
                return;
            }
            var snap=await Task.Run(()=>engine.State(cfg.Source),token);
            if(token.IsCancellationRequested)return;
            state=snap;
            BaseVer.Text=state?.BaseVersion??"—";LastVer.Text=state?.LatestVersion??"—";
            bool stale=state!=null && state.BaseVersion!=state.BaselineVersion;
            LegacyTag.IsVisible=state==null || state.LegacyBase || stale;
            VersionNote.Text=stale?"旧基线已推进，请重新制作底包":state==null?"尚未制作底包":"旧快照起编";
            FullHint.Text="对比底包  "+BaseVer.Text;
            DeltaHint.Text="对比上一版本  "+LastVer.Text;
            FullBtn.IsEnabled=PreviewFull.IsEnabled=state!=null && !stale;
            DeltaBtn.IsEnabled=PreviewDelta.IsEnabled=state!=null;
            if(current==Page.History)
            {
                var history=await Task.Run(()=>engine.Recent(cfg.Source),token);
                if(token.IsCancellationRequested)return;
                HistoryRows.ItemsSource=history;
                EmptyHistory.IsVisible=history.Count==0;
                EmptyHistory.Text=state==null?"暂无版本记录":"旧快照已接入。下一次制作后将显示版本记录。";
                HistoryNote.Text=$"当前工程共显示 {history.Count} 条记录    ·    最近 500 条    ·    历史从新版首次制作开始";
            }
            var result=await Task.Run(()=>engine.Inspect(cfg,token),token);
            if(token.IsCancellationRequested)return;
            scan=result;
            Count.Text=$"{scan.Files.Count:N0}";
            Size.Text=Disk.Pretty(scan.Bytes);
            FilterRows();
        }
        catch(OperationCanceledException){}
        catch(Exception e)
        {
            if(token.IsCancellationRequested)return;
            scan=null;
            Count.Text=Size.Text="—";
            FilterRows();
            if(current==Page.Remote){ApplyBtn.IsEnabled=false;OutputStats.Text="无法读取输出目录";}
            ShowStatus(e.Message,true);
        }
        finally
        {
            if(refreshToken==cancel)refreshToken=null;
            cancel.Dispose();
        }
    }

    void Switch(Tab next)
    {
        tab=next;
        IgnoredTab.Classes.Set("active",tab==Tab.Ignored);
        KeepTab.Classes.Set("active",tab==Tab.Kept);
        ChangesTab.Classes.Set("active",tab==Tab.Preview);
        LogTab.Classes.Set("active",tab==Tab.Log);
        Table.IsVisible=tab!=Tab.Log;
        LogView.IsVisible=ClearLog.IsVisible=tab==Tab.Log;
        AddKeep.IsVisible=RemoveKeep.IsVisible=tab==Tab.Kept;
        KeepBtn.IsVisible=ParentBtn.IsVisible=tab==Tab.Ignored;
        Search.IsVisible=tab!=Tab.Log;
        Filter.IsVisible=tab is Tab.Ignored or Tab.Preview;
        Filter.ItemsSource=tab==Tab.Preview?new[]{"全部改动","新增","修改","删除"}:new[]{"全部类型","文件夹","文件"};
        Filter.SelectedIndex=0;
        Search.Text="";
        Search.Watermark=tab==Tab.Ignored?"搜索路径或规则":"搜索相对路径";
        KindLabel.Text=tab==Tab.Preview?"变更":"类型";
        OriginLabel.Text=tab==Tab.Preview?"文件大小":"来源";
        DetailLabel.Text=tab==Tab.Preview?"制作方式":tab==Tab.Kept?"保留范围":"命中规则";
        FilterRows();
    }

    void FilterRows()
    {
        if(!ready || updating) return;
        updating=true;
        try
        {
            var keep=Includes();
            var ignored=scan?.Ignored??[];
            IgnoredTab.Content=$"忽略清单  {ignored.Count}";
            KeepTab.Content=$"保留规则  {keep.Length}";
            RunPreview.IsVisible=tab==Tab.Preview && preview!=null && task==null;
            RunPreview.Content=Engine.Name(previewMode);
            if(tab==Tab.Log)
            {
                Summary.Text=page==Page.Remote?"应用前自动备份，支持撤销上一次应用。":"任务日志仅保留本次启动以来的最近 500 条记录";
                return;
            }
            var rows=tab switch{
                Tab.Ignored=>ignored,
                Tab.Kept=>keep.Select(p=>new Row(p,"保留","强制包含","路径、子项及 .meta")).ToList(),
                _=>preview?.Rows??[]
            };
            string q=(Search.Text??"").Trim();
            string? type=Filter.SelectedIndex>0 && Filter.IsVisible ? Filter.SelectedItem as string:null;
            bool Hit(string s)=>s.Contains(q,StringComparison.OrdinalIgnoreCase);
            shown=rows.Where(r=>(type==null||r.Kind==type) &&
                (q.Length==0||Hit(r.Path)||Hit(r.Origin)||Hit(r.Detail))).ToList();
            Rows.ItemsSource=shown;
            Empty.IsVisible=shown.Count==0;
            Empty.Text=tab==Tab.Preview&&preview==null?"点击热更卡片上的「预览」，查看改动文件":
                rows.Count!=0?"没有匹配项":tab==Tab.Ignored?scan==null?"等待工程扫描":"没有命中的忽略项":
                tab==Tab.Kept?"暂无保留规则，可添加文件夹":"当前没有改动";
            int dirs=shown.Count(r=>r.Kind=="文件夹");
            Summary.Text=tab switch{
                Tab.Ignored=>$"{dirs} 个文件夹  ·  {shown.Count-dirs} 个文件     整目录忽略时仅列一项",
                Tab.Kept=>"保留规则优先于忽略规则，变更保存在本机。",
                _=>preview==null?"预览不会修改版本和输出":$"{preview.Title}    {preview.Summary}    {Disk.Pretty(preview.Bytes)}"
            };
            Selection();
        }
        finally { updating=false; }
    }

    static TextBlock Cell(string text,int col,Grid grid,string color="#354967")
    {
        var item=new TextBlock{Text=text,Foreground=Brush.Parse(color),TextTrimming=TextTrimming.CharacterEllipsis,
            VerticalAlignment=VerticalAlignment.Center,Margin=new Thickness(0,0,8,0)};
        Grid.SetColumn(item,col);
        grid.Children.Add(item);
        ToolTip.SetTip(item,text);
        return item;
    }

    static Control TableRow(Row row)
    {
        var grid=new Grid{ColumnDefinitions=new ColumnDefinitions("*,106,140,200"),Margin=new Thickness(20,0,19,0),Height=37};
        bool folder=row.Kind=="文件夹"||row.Kind=="保留";
        var icon=new Symbol{Kind=folder?"folder":"file",Ink=folder?"#3972E5":"#8192AD",HorizontalAlignment=HorizontalAlignment.Left};
        grid.Children.Add(icon);
        Cell(row.Path,0,grid,"#213450").Margin=new Thickness(26,0,10,0);
        var colors=row.Kind switch{
            "新增" or "保留"=>("#E1F6EE","#14765E"),"修改"=>("#FFF2D8","#A36814"),
            "删除"=>("#FFEBED","#BB394C"),"文件夹"=>("#EAF1FF","#3460BF"),_=>("#EEF2F7","#586983")};
        var badge=new Border{CornerRadius=new CornerRadius(5),Background=Brush.Parse(colors.Item1),
            HorizontalAlignment=HorizontalAlignment.Left,VerticalAlignment=VerticalAlignment.Center,Padding=new Thickness(8,3),
            Child=new TextBlock{Text=row.Kind,Foreground=Brush.Parse(colors.Item2),FontSize=12}};
        Grid.SetColumn(badge,1);grid.Children.Add(badge);
        Cell(row.Origin,2,grid,"#5B6E8B");
        Cell(row.Detail,3,grid,"#5B6E8B");
        return new Border{Child=grid,BorderBrush=Brush.Parse("#EDF1F7"),BorderThickness=new Thickness(0,0,0,1)};
    }
    static Control HistoryItem(HistoryRow row)
    {
        var grid=new Grid{ColumnDefinitions=new ColumnDefinitions("170,120,90,90,*,100,90"),Margin=new Thickness(18,0),Height=44};
        string[] values=[row.At,row.Action,row.Base,row.Latest,row.Changes,row.Volume,row.Time];
        for(int i=0;i<values.Length;i++)Cell(values[i],i,grid,i==3?"#245DD8":"#354967");
        return grid;
    }

    string[] Selected()=>Rows.SelectedItems?.OfType<Row>().Select(x=>x.Path).ToArray()??[];
    static IEnumerable<string> Parents(string relative)
    {
        string p=relative.TrimEnd('/');
        while(p.LastIndexOf('/') is int i && i>0) { p=p[..i];yield return p; }
    }
    string? ParentOfSelection()
    {
        var paths=Selected();
        if(paths.Length==0) return null;
        return Parents(paths[0]).FirstOrDefault(f=>paths.All(p=>p.StartsWith(f+"/",StringComparison.OrdinalIgnoreCase)));
    }
    void Selection()
    {
        var parent=ParentOfSelection();
        KeepBtn.IsEnabled=RemoveKeep.IsEnabled=Rows.SelectedItems?.Count>0 && task==null;
        ParentBtn.IsEnabled=parent!=null && task==null;
        ParentBtn.Content=parent==null||parent.Length>23?"保留上级文件夹":$"保留 {parent}/";
        ToolTip.SetTip(ParentBtn,parent);
    }

    void OnRightClick(object? sender,PointerPressedEventArgs e)
    {
        if(!e.GetCurrentPoint(Rows).Properties.IsRightButtonPressed || task!=null)return;
        var item=Rows.GetVisualAt(e.GetPosition(Rows)) as Control;
        var row=(e.Source as Control)?.DataContext as Row ?? item?.DataContext as Row;
        if(row==null)return;
        if(Rows.SelectedItems?.Contains(row)!=true)Rows.SelectedItem=row;
        var menu=new ContextMenu();
        void Add(string label,Action cmd)
        {
            var el=new MenuItem{Header=label};
            el.Click+=(_,_)=>cmd();
            menu.Items.Add(el);
        }
        if(tab==Tab.Ignored)
        {
            Add("保留所选",()=>Edit(Selected(),false));
            foreach(var parent in Parents(row.Path)) Add("保留 "+parent+"/",()=>Edit([parent],false));
        }
        if(tab==Tab.Kept)Add("取消保留",()=>Edit(Selected(),true));
        Add("复制路径",()=>_ = CopyText(true));
        menu.Open(Rows);
        e.Handled=true;
    }
    void Edit(string[] changes,bool remove)
    {
        if(changes.Length==0||task!=null)return;
        Try(()=>{
            if(changes.Any(s=>s.Contains(',')||s.Contains('，')))throw new IOException("路径中包含逗号，无法保存");
            var paths=changes.Select(p=>p.Replace('\\','/').Trim('/'));
            var updated=remove?Includes().Except(paths,StringComparer.OrdinalIgnoreCase):
                Includes().Union(paths,StringComparer.OrdinalIgnoreCase);
            string keep=string.Join(",",updated);
            var cfg=engine.LoadConfig() with {Include=keep, Extra=Inputs().Extra};
            engine.SaveConfig(cfg);
            Include.Text=keep;
            ShowStatus(remove?"已取消保留，重新检查忽略规则":"已保存保留规则，工程 .gitignore 保持不变");
            SettingsChanged();
        });
    }
    async Task CopyText(bool selection)
    {
        try
        {
            string text=tab==Tab.Log?string.Join(Environment.NewLine,Messages):selection?
                string.Join(Environment.NewLine,Selected()):
                string.Join(Environment.NewLine,shown.Select(r=>$"{r.Path}\t{r.Kind}\t{r.Origin}\t{r.Detail}"));
            if(!string.IsNullOrEmpty(text)&&Clipboard!=null)
            {
                await Clipboard.SetTextAsync(text);
                ShowStatus("已复制到剪贴板");
            }
        }
        catch(Exception e) {ShowStatus(e.Message,true);}
    }

    async Task<bool> Confirm(string title,string description,string label)
    {
        var dialog=new Window{Title=title,Icon=Icon,Width=460,SizeToContent=SizeToContent.Height,CanResize=false,
            WindowStartupLocation=WindowStartupLocation.CenterOwner,Background=Brushes.White,
            FontFamily=FontFamily,ShowInTaskbar=false};
        var no=new Button{Content="取消",Padding=new Thickness(20,8)};
        var yes=new Button{Content=label,Background=Brush.Parse("#285EDB"),Foreground=Brushes.White,Padding=new Thickness(20,8)};
        dialog.Content=new StackPanel{Margin=new Thickness(24),Spacing=16,Children={
            new TextBlock{Text=title,FontSize=18,FontWeight=FontWeight.SemiBold},
            new TextBlock{Text=description,TextWrapping=TextWrapping.Wrap,LineHeight=23,Foreground=Brush.Parse("#455773")},
            new StackPanel{Orientation=Orientation.Horizontal,Spacing=10,HorizontalAlignment=HorizontalAlignment.Right,Children={no,yes}}
        }};
        no.Click+=(_,_)=>dialog.Close(false);yes.Click+=(_,_)=>dialog.Close(true);
        dialog.KeyDown+=(_,e)=>{if(e.Key==Key.Escape)dialog.Close(false);};
        return await dialog.ShowDialog<bool>(this);
    }

    async Task Make(Mode mode,bool dry)
    {
        if(task!=null)return;
        var cfg=Inputs();
        if(!dry && mode==Mode.Base && !await Confirm("制作底包",
            $"将打包全部有效文件，替换原有底包快照和输出目录。\n\n工程  {cfg.Source}\n输出  {engine.Output}","开始制作"))return;
        Result? result=null;
        await Execute((dry?"预览":"")+Engine.Name(mode),token=>result=engine.Package(cfg,mode,dry,token));
        if(result!=null && dry)
        {
            preview=result; previewMode=mode; previewSettings=cfg;
            Switch(Tab.Preview);
        }
    }
    async Task Apply(bool undo)
    {
        try
        {
            var cfg=Inputs();
            string title=undo?"撤销上次应用":"应用包";
            string body=undo?$"将恢复覆盖或删除前的文件，并撤回上次新增的文件。\n\n工程  {engine.RestoreTarget()}":
                $"{OutputStats.Text}\n\n目标  {cfg.Target}\n\n将覆盖同名文件并按删除清单移除文件，操作前自动备份。";
            if(await Confirm(title,body,title)) await Execute(title,token=>engine.Apply(cfg,undo,token));
        }
        catch(Exception e){ShowStatus(e.Message,true);}
    }
    void Busy(bool running)
    {
        foreach(var c in new Control[]{BuildNav,RemoteNav,HistoryNav,Settings,Source,Target,Options,
            Browse,Cards,ApplyCard,Refresh,AddKeep,OpenFolder}) c.IsEnabled=!running;
        Running.IsVisible=running;
        FooterActions.IsVisible=!running&&page==Page.Build;
        Cancel.IsEnabled=true;
        Selection();
    }

    async Task Execute(string title,Action<CancellationToken> action)
    {
        if(task!=null)return;
        refreshToken?.Cancel();
        var job=task=new();
        Busy(true);
        Cancel.IsVisible=title is not ("撤销制作" or "清理输出");
        preview=null; previewSettings=null;
        Switch(Tab.Log);
        Log(title);
        var watch=Stopwatch.StartNew();
        Bar.IsIndeterminate=true;
        ShowStatus("正在"+title);
        string finish="";
        bool failed=false;
        engine.Log=line=>Dispatcher.UIThread.Post(()=>Log(line));
        engine.Progress=p=>Dispatcher.UIThread.Post(()=>{
            if(task!=job||job.IsCancellationRequested)return;
            Bar.IsIndeterminate=p.Total==0;
            Bar.Value=p.Size==0?(double)p.Done/Math.Max(1,p.Total):Math.Min(1.0,(double)p.Bytes/p.Size);
            string eta=p.Rate>0 && p.Size>p.Bytes?$"  ·  剩余约 {Math.Ceiling((p.Size-p.Bytes)/p.Rate)} 秒":"";
            if(p.Step is "保存版本" or "更新工程")Cancel.IsEnabled=false;
            ShowStatus(p.Total==0?p.Step+"…":$"{p.Step}   {p.Done:N0} / {p.Total:N0}   {Bar.Value:P0}  ·  {Disk.Pretty((long)p.Rate)}/s{eta}");
        });
        try
        {
            await Task.Run(()=>action(job.Token));
            finish=$"{title}完成   ·   {watch.Elapsed.TotalSeconds:0.00} 秒";
            if(title=="撤销制作")Source.Text=engine.LoadConfig().Source;
        }
        catch(OperationCanceledException){finish="任务已取消";}
        catch(Exception e){finish=title+"失败   "+e.Message;failed=true;}
        finally
        {
            task=null;
            job.Dispose();
            Busy(false);
            ShowStatus(finish,failed);
            Log(finish);
            Reload();
        }
    }
}
