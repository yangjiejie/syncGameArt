using System.Diagnostics;

namespace Mygit;

public enum Mode { Base, Full, Incremental }
public record Result(string Title, List<Row> Rows, int Added, int Updated, int Deleted, long Bytes)
{
    public string Summary => $"新增 {Added:N0}   修改 {Updated:N0}   删除 {Deleted:N0}";
}

public sealed partial class Engine
{
    public const string Pending = "pendingDelList.txt";
    public string Root { get; }
    public string Client { get; }
    public string Output => Path.Combine(Root,"输出");
    string ConfigPath => Path.Combine(Client,"config.json");
    string SnapshotPath => Path.Combine(Client,"snapshot.json");
    string BackupPath => Path.Combine(Client,"undo","snapshot.bak");
    string Db => Path.Combine(Client,"mygit.db");
    public Action<string> Log { get; set; } = _=>{};
    public Action<Meter> Progress { get; set; } = _=>{};

    public Engine(string root)
    {
        Root=Disk.Normalize(root);
        Client=Path.Combine(Root,"client");
        if(!Directory.Exists(Client) && (File.Exists(Path.Combine(Root,"snapshot.json")) ||
            File.Exists(Path.Combine(Root,"config.json")))) Client=Root;
    }

    public Config LoadConfig() => Disk.Read<Config>(ConfigPath) ?? new();
    public void SaveConfig(Config config)=>Disk.Write(ConfigPath,config);
    public List<HistoryRow> Recent(string source)
    {
        if (!File.Exists(Db)) return [];
        using var db=new History(Db,true);
        return db.Read(source);
    }
    void Record(string source,string name,Snapshot? state,string changes,long bytes,Stopwatch time)
    {
        try { using var db=new History(Db); db.Record(source,name,state,changes,bytes,time.Elapsed.TotalSeconds); }
        catch(Exception e) { Log("版本快照已保存，历史记录写入失败  "+e.Message); }
    }
    FileStream Lock()
    {
        Directory.CreateDirectory(Client);
        try { return new(Path.Combine(Client,".mygit.lock"),FileMode.OpenOrCreate,FileAccess.ReadWrite,FileShare.None,1,FileOptions.DeleteOnClose); }
        catch(IOException e) { throw new IOException("其他窗口正在操作此工程，请稍后重试",e); }
    }
    public static string Name(Mode mode)=>mode switch{Mode.Base=>"制作底包",Mode.Full=>"全量热更",_=>"增量热更"};
    public Snapshot? State(string? source=null)
    {
        var s=Disk.Read<Snapshot>(SnapshotPath);
        if(s==null) return null;
        var original=s.Source??LoadConfig().Source;
        if(source!=null && !Disk.Same(source,original)) return null;
        var baseline=s.Base??s.Files??throw new IOException("快照缺少底包记录");
        var last=s.Last??baseline;
        s=s with { Source=Disk.Normalize(original), Base=baseline, Last=last, Files=null };
        if (string.IsNullOrWhiteSpace(s.BaseVersion))
        {
            bool same=baseline.Count==last.Count && baseline.All(x=>last.TryGetValue(x.Key,out var v)&&v==x.Value);
            s=s with {BaseVersion="V1.0",LatestVersion=same?"V1.0":"V1.1",LegacyBase=true,BaselineVersion="V1.0"};
        }
        return s;
    }
    public void CheckSource(string source)
    {
        if(!Directory.Exists(source)) throw new IOException("未找到工程目录  "+source);
        if (Disk.Inside(Root,source)||Disk.Inside(source,Root))
            throw new IOException("请将 Unity 工程与工具目录分开放置，避免重复打包或覆盖工程");
        Disk.CheckLink(source);
        Disk.CheckLink(Output);
    }
    public Scan Inspect(Config cfg,CancellationToken token)
    {
        CheckSource(cfg.Source);
        return new Rules(cfg).Read(cfg.Source,token);
    }

    public Result Package(Config config,Mode mode,bool preview,CancellationToken token)
    {
        using var guard=Lock();
        var watch=Stopwatch.StartNew();
        string source=Disk.Normalize(config.Source);
        CheckSource(source);
        var original=State();
        var old=original!=null && Disk.Same(source,original.Source!)?original:null;
        if(mode!=Mode.Base && old==null) throw new IOException("当前工程还没有底包，请先制作底包");
        if(mode==Mode.Full && old!.BaseVersion!=old.BaselineVersion)
            throw new IOException("旧版已覆盖底包基线，请重做底包后再使用全量热更");
        var versions=old?.Next(mode==Mode.Base)??("V1.0","V1.0");
        string title=Name(mode);
        if(mode!=Mode.Base) Log($"{title}  对比 {(mode==Mode.Full?old!.BaseVersion:old!.LatestVersion)}");
        Progress(new("扫描工程",0,0,0,0,0));
        var rules=new Rules(config);
        var scan=rules.Read(source,token);
        Log($"扫描完成  {scan.Files.Count:N0} 个文件   {Disk.Pretty(scan.Bytes)}   {Math.Clamp(config.Workers,1,64)} 线程   {watch.Elapsed.TotalSeconds:0.00} 秒");
        string stage=Path.Combine(Root,".mygit-package-"+Guid.NewGuid().ToString("N"));
        if(!preview) Directory.CreateDirectory(stage);
        try
        {
            bool isBase=mode==Mode.Base;
            var transferTime=Stopwatch.StartNew();
            string phase=isBase&&!preview?"复制与校验":"比对文件";
            var current=Transfer.Run(source,isBase&&!preview ? stage : null,scan.Files,
                phase,Progress,token,config.Workers);
            Log($"{phase}完成   {transferTime.Elapsed.TotalSeconds:0.00} 秒");
            var reference=mode switch { Mode.Base=>null, Mode.Full=>old!.Base, _=>old!.Last };
            var changed=new List<Asset>();
            var rows=new List<Row>();
            long size=0;
            int added=0;
            foreach(var file in scan.Files)
            {
                string? before=null;
                if(reference!=null && reference.TryGetValue(file.Key,out before) && before==current[file.Key]) continue;
                if (before==null) added++;
                size+=file.Size;
                changed.Add(file);
                if(preview) rows.Add(new(file.Key.Replace('\\','/'),before==null?"新增":"修改",Disk.Pretty(file.Size),title));
            }
            var deleted=reference?.Keys.Where(k=>!current.ContainsKey(k) && !rules.Skips(k)).Order().ToArray()??[];
            foreach(string path in deleted)
            {
                ValidateKey(path);
                if(preview) rows.Add(new(path.Replace('\\','/'),"删除","—",title));
            }
            var result=new Result(title,rows,added,changed.Count-added,deleted.Length,size);
            Log($"{result.Summary}   {Disk.Pretty(size)}");
            token.ThrowIfCancellationRequested();
            if(preview) { Log("预览完成，输出和版本保持不变"); return result; }
            if(!isBase)
            {
                var written=Transfer.Run(source,stage,changed,"复制变更",Progress,token,config.Workers);
                foreach(var file in written)
                    if (file.Value!=current[file.Key]) throw new IOException("比对后文件发生变化，请重试  "+file.Key);
            }
            File.WriteAllLines(Path.Combine(stage,Pending),deleted.Select(k=>k.Replace('\\','/')));
            var state=new Snapshot {Source=source, Base=isBase?current:old!.Base, Last=current,
                BaseVersion=versions.Item1,LatestVersion=versions.Item2,
                BaselineVersion=isBase?versions.Item1:old!.BaselineVersion,
                LegacyBase=!isBase && old!.LegacyBase,Pending=deleted };
            token.ThrowIfCancellationRequested();
            Progress(new("保存版本",0,0,0,0,0));
            Publish(stage,state,original);
            try { SaveConfig(config); } catch (Exception e) { Log("保存配置失败  "+e.Message); }
            Record(source,title,state,result.Summary,size,watch);
            Log($"{title}耗时   {watch.Elapsed.TotalSeconds:0.00} 秒");
            Log(state.Describe());
            Log("输出目录  "+Output);
            return result;
        }
        finally { Cleanup(stage); }
    }

    void Cleanup(string path)
    {
        try { Disk.RemoveTree(path); }
        catch(Exception e) { Log("临时目录清理失败  "+path+"  "+e.Message); }
    }
    void Publish(string stage,Snapshot next,Snapshot? previous)
    {
        string backup=stage+".previous";
        string saved=BackupPath+"."+Guid.NewGuid().ToString("N");
        Disk.Write(saved,previous);
        bool had=Directory.Exists(Output);
        bool moved=false;
        string undoCopy=saved+".old";
        try
        {
            if(had) Disk.MoveDir(Output,backup);
            Disk.MoveDir(stage,Output);
            moved=true;
            if(File.Exists(BackupPath)) File.Move(BackupPath,undoCopy);
            File.Move(saved,BackupPath);
            try { Disk.Write(SnapshotPath,next); }
            catch { File.Delete(BackupPath); throw; }
        }
        catch
        {
            if(File.Exists(undoCopy)) File.Move(undoCopy,BackupPath,true);
            if(moved) Disk.MoveDir(Output,stage);
            if(Directory.Exists(backup)) Disk.MoveDir(backup,Output);
            throw;
        }
        finally { File.Delete(saved); }
        try { File.Delete(undoCopy); } catch (IOException e) { Log(e.Message); }
        Cleanup(backup);
    }
    public void UndoMake()
    {
        using var guard=Lock();
        var watch=Stopwatch.StartNew();
        if(!File.Exists(BackupPath)) throw new IOException("没有可撤销的制作记录");
        var current=State();
        var prev=Disk.Read<Snapshot>(BackupPath);
        if(prev==null) File.Delete(SnapshotPath);
        else
        {
            if(prev.Base==null && prev.Files==null) throw new IOException("备份快照无效");
            Disk.Write(SnapshotPath,prev);
        }
        var restored=State();
        if(restored!=null && !Disk.Same(restored.Source!,LoadConfig().Source))
            SaveConfig(LoadConfig() with {Source=restored.Source!});
        File.Delete(BackupPath);
        Record(restored?.Source??current?.Source??LoadConfig().Source,"撤销制作",restored,"回退版本",0,watch);
        Log("已撤销上次制作，输出包保持不变，请重新制作后再同步");
    }
    public void Clean()
    {
        using var guard=Lock();
        Disk.RemoveTree(Output);
        Directory.CreateDirectory(Output);
        File.WriteAllText(Path.Combine(Output,Pending),"");
        Log("已清理输出目录，原有快照和版本保持不变");
    }
    public void OpenOutput()
    {
        Directory.CreateDirectory(Output);
        Process.Start(new ProcessStartInfo(Output){UseShellExecute=true});
    }
    static void ValidateKey(string key)
    {
        if(Path.IsPathRooted(key)||key.Split(['/','\\']).Any(p=>p is "" or "." or ".." ||
           p!=p.TrimEnd('.',' ') || p.IndexOfAny(Path.GetInvalidFileNameChars())>=0))
            throw new InvalidDataException("无效文件路径  "+key);
    }
}
