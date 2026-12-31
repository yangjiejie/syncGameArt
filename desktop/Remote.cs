namespace Mygit;

public sealed partial class Engine
{
    string Latest => Path.Combine(Client,"remote_undo","latest");
    record Backup(string Target,int Format=0,Dictionary<string,string>? Created=null);
    static List<Asset> ListPackage(string folder,bool legacy=false,bool output=true)
    {
        var files=new List<Asset>();
        void Visit(DirectoryInfo dir)
        {
            foreach(var entry in dir.EnumerateFileSystemInfos())
            {
                if(entry.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new IOException("包内不能包含链接  "+entry.Name);
                if(entry is DirectoryInfo sub) Visit(sub);
                else
                {
                    var name=Path.GetRelativePath(folder,entry.FullName);
                    if ((output&&name.Equals(Pending,StringComparison.OrdinalIgnoreCase)) ||
                        (legacy&&name.Equals("meta.json",StringComparison.OrdinalIgnoreCase))) continue;
                    files.Add(new(name,((FileInfo)entry).Length));
                }
            }
        }
        Disk.CheckLink(folder);
        Visit(new DirectoryInfo(folder));
        return files;
    }
    static string[] PendingKeys(string output)
    {
        var list=Path.Combine(output,Pending);
        if(!File.Exists(list)) return [];
        Disk.CheckLink(list);
        var keys=File.ReadAllLines(list).Where(x=>!string.IsNullOrWhiteSpace(x))
            .Select(x=>x.Replace('/',Path.DirectorySeparatorChar)).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();
        foreach(string key in keys) ValidateKey(key);
        return keys;
    }
    public (int Files,int Deleted,long Size) OutputInfo()
    {
        if(!Directory.Exists(Output)) return (0,0,0);
        var files=ListPackage(Output);
        return (files.Count,PendingKeys(Output).Length,files.Sum(x=>x.Size));
    }
    public string? RestoreTarget() => Disk.Read<Backup>(Path.Combine(Latest,"meta.json"))?.Target;

    public void Apply(Config cfg, bool undo,CancellationToken token)
    {
        using var guard=Lock();
        var meta=undo?Disk.Read<Backup>(Path.Combine(Latest,"meta.json")):null;
        if(undo && meta==null) throw new IOException("没有可撤销的应用记录");
        string target=Disk.Normalize(meta?.Target??cfg.Target);
        CheckSource(target);
        string source=meta==null?Output:meta.Format==2?Path.Combine(Latest,"previous"):Latest;
        if(!Directory.Exists(source)) throw new IOException("未找到可用的包或备份目录");
        Progress(new("检查文件列表",0,0,0,0,0));
        var files=ListPackage(source,meta?.Format==0,!undo);
        string[] deletes=undo?meta!.Created?.Keys.ToArray()??[]:PendingKeys(Output);
        var old=new List<Asset>();
        var created=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var all=new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        var removing=new HashSet<string>(deletes,StringComparer.OrdinalIgnoreCase);
        foreach(string key in files.Select(x=>x.Key).Concat(deletes))
        {
            token.ThrowIfCancellationRequested();
            if(!all.Add(key)) throw new IOException("包内覆盖和删除路径冲突  "+key);
            string path=Disk.SafeFile(target,key);
            if(Directory.Exists(path)) throw new IOException("目标为文件夹  "+key);
            if(File.Exists(path)) old.Add(new(key,new FileInfo(path).Length));
            else if(!removing.Contains(key)) created.Add(key);
        }
        if(all.Count==0) throw new IOException("包内没有可应用的变更");
        if(undo && meta!.Created!=null)
        {
            var remove=old.Where(f=>removing.Contains(f.Key)).ToList();
            var check=Transfer.Run(target,null,remove,"检查新增文件",Progress,token,cfg.Workers);
            foreach(var item in check)
                if(item.Value!=meta.Created[item.Key])
                    throw new IOException("新增文件已被修改，为避免丢失编辑已停止撤销  "+item.Key);
        }
        string scratch=Path.Combine(Client,"remote_undo",Guid.NewGuid().ToString("N"));
        string backup=Path.Combine(scratch,"previous");
        string stage=Path.Combine(target,".mygit-apply-"+Guid.NewGuid().ToString("N"));
        string previous=scratch+".old";
        var touched=new List<string>();
        bool retain=false;
        try
        {
            Directory.CreateDirectory(backup);
            Directory.CreateDirectory(stage);
            Transfer.Run(target,backup,old,"备份目标文件",Progress,token,cfg.Workers);
            var incoming=Transfer.Run(source,stage,files,"复制包文件",Progress,token,cfg.Workers);
            var additions=incoming.Where(k=>created.Contains(k.Key)).ToDictionary();
            Disk.Write(Path.Combine(scratch,"meta.json"),new Backup(target,2,additions));
            token.ThrowIfCancellationRequested();
            Progress(new("更新工程",0,0,0,0,0));
            foreach(var f in files)
            {
                string dest=Disk.SafeFile(target,f.Key);
                Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
                File.Move(Path.Combine(stage,f.Key),dest,!created.Contains(f.Key));
                touched.Add(f.Key);
            }
            foreach(var f in old.Where(f=>removing.Contains(f.Key)))
            {
                File.Delete(Disk.SafeFile(target,f.Key));
                touched.Add(f.Key);
            }
            if(Directory.Exists(Latest)) Disk.MoveDir(Latest,previous);
            if(!undo) Disk.MoveDir(scratch,Latest);
        }
        catch
        {
            retain=true;
            foreach(var key in touched.AsEnumerable().Reverse())
            {
                string dst=Disk.SafeFile(target,key);
                Disk.DeleteFile(dst);
                if(!created.Contains(key)) File.Copy(Path.Combine(backup,key),dst);
            }
            if(Directory.Exists(previous)) Disk.MoveDir(previous,Latest);
            retain=false;
            throw;
        }
        finally
        {
            Cleanup(stage);
            if(!retain) Cleanup(scratch);
            else Log("保留恢复备份  "+scratch);
        }
        Cleanup(previous);
        Log($"{(undo?"撤销应用":"应用包")}完成  写入 {files.Count:N0}   删除 {touched.Count-files.Count:N0}");
        if(!undo)
        {
            try { SaveConfig(LoadConfig() with {Target=target}); }
            catch(Exception e) { Log("应用已完成，保存目标路径失败  "+e.Message); }
        }
    }
}
