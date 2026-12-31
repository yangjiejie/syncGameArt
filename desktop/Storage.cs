using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Mygit;

public record Config
{
    public string Source { get; init; } = @"D:\studycode\SCG";
    public string Target { get; init; } = @"D:\studycode\SCG";
    public string Extra { get; init; } = "";
    public string Include { get; init; } = "Assets/Art";
    public int Workers { get; init; } = 24;
}
public record Snapshot
{
    public string? Source { get; init; }
    public Dictionary<string,string> Base { get; init; } = null!;
    public Dictionary<string,string> Last { get; init; } = null!;
    public string[] Pending { get; init; } = [];
    public string BaseVersion { get; init; } = "";
    public string LatestVersion { get; init; } = "";
    public string BaselineVersion { get; init; } = "";
    public bool LegacyBase { get; init; }
    public Dictionary<string,string>? Files { get; init; }

    public (string Base, string Latest) Next(bool rebuild)
    {
        var v=Version.Parse(LatestVersion.TrimStart('V','v'));
        return rebuild ? ($"V{v.Major+1}.0",$"V{v.Major+1}.0") : (BaseVersion,$"V{v.Major}.{v.Minor+1}");
    }

    public string Describe() => $"底包版本 {BaseVersion}    最新版本 {LatestVersion}" + (LegacyBase ? "    （旧快照起编）" : "");
}

public static class Disk
{
    public static readonly JsonSerializerOptions Json = new()
    {
        PropertyNamingPolicy=JsonNamingPolicy.SnakeCaseLower,
        PropertyNameCaseInsensitive=true, DefaultIgnoreCondition=JsonIgnoreCondition.WhenWritingNull,
        WriteIndented=true, Encoder=JavaScriptEncoder.UnsafeRelaxedJsonEscaping
    };
    public static T? Read<T>(string file)
    {
        if (!File.Exists(file)) return default;
        using var stream=File.OpenRead(file);
        return JsonSerializer.Deserialize<T>(stream,Json);
    }
    public static void Write<T>(string file,T data)
    {
        Directory.CreateDirectory(Path.GetDirectoryName(file)!);
        string temp = file + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var stream = new FileStream(temp,FileMode.CreateNew,FileAccess.Write,FileShare.None))
                JsonSerializer.Serialize(stream,data,Json);
            File.Move(temp,file,true);
        }
        finally { File.Delete(temp); }
    }
    public static string Normalize(string path)
    {
        if (string.IsNullOrWhiteSpace(path)) throw new IOException("请选择工程目录");
        return Path.TrimEndingDirectorySeparator(Path.GetFullPath(path));
    }
    public static bool Same(string a,string b) => Normalize(a).Equals(Normalize(b),StringComparison.OrdinalIgnoreCase);
    public static bool Inside(string path,string root) => Same(path,root) ||
        Normalize(path).StartsWith(Path.EndsInDirectorySeparator(Normalize(root)) ? Normalize(root) :
            Normalize(root) + Path.DirectorySeparatorChar,StringComparison.OrdinalIgnoreCase);
    public static void CheckLink(string path)
    {
        if ((Directory.Exists(path)||File.Exists(path)) && File.GetAttributes(path).HasFlag(FileAttributes.ReparsePoint))
            throw new IOException("不能通过符号链接操作文件  "+path);
    }
    public static string SafeFile(string root, string key)
    {
        string[] parts=key.Split(['/', '\\']);
        if (Path.IsPathRooted(key) || parts.Any(s=>s is "" or "." or ".." || s!=s.TrimEnd(' ','.')
            || s.IndexOfAny(Path.GetInvalidFileNameChars())>=0))
            throw new InvalidDataException("无效的相对路径  "+key);
        string current=root;
        foreach (string part in parts)
        {
            current=Path.Combine(current,part);
            CheckLink(current);
        }
        if (!Inside(current,root)) throw new InvalidDataException("路径越界  "+key);
        return current;
    }
    public static void MoveDir(string source,string target)
    {
        for(int i=0;;i++)
        {
            try { Directory.Move(source,target); return; }
            catch(Exception e) when (i<5 && (e is IOException or UnauthorizedAccessException)
                && Directory.Exists(source) && !Directory.Exists(target)) { Thread.Sleep(50*(i+1)); }
        }
    }
    public static void DeleteFile(string file)
    {
        if (!File.Exists(file)) return;
        if (File.GetAttributes(file).HasFlag(FileAttributes.ReadOnly))
            File.SetAttributes(file,FileAttributes.Normal);
        File.Delete(file);
    }
    public static void RemoveTree(string folder)
    {
        if (!Directory.Exists(folder)) return;
        CheckLink(folder);
        foreach (var entry in new DirectoryInfo(folder).EnumerateFileSystemInfos())
        {
            if (entry.Attributes.HasFlag(FileAttributes.ReparsePoint)) entry.Delete();
            else if (entry is DirectoryInfo) RemoveTree(entry.FullName);
            else DeleteFile(entry.FullName);
        }
        Directory.Delete(folder);
    }
    public static string Pretty(long bytes)
    {
        double value=bytes;
        string[] units = ["B","KiB","MiB","GiB","TiB"];
        int i=0;
        while (value>=1024 && i<units.Length-1) { value/=1024; i++; }
        return $"{value:0.##} {units[i]}";
    }
}
