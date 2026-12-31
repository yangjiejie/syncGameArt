using System.Text;
using System.Text.RegularExpressions;

namespace Mygit;

public record Row(string Path, string Kind, string Origin, string Detail);
public record Scan(List<Asset> Files, List<Row> Ignored)
{
    public long Bytes => Files.Sum(x => x.Size);
}

public sealed class Rules
{
    static readonly string[] Defaults = ["Library","Temp","Logs","obj","Build","Builds",".vs",
        ".git","MemoryCaptures","node_modules","UserSettings"];
    record Rule(string Origin, string Text, Regex Pattern, bool Directory, bool Negated);
    readonly List<Rule> rules = [];
    readonly string[] included;
    const StringComparison CI = StringComparison.OrdinalIgnoreCase;
    public static string[] Entries(string s) => s.Replace('\\','/').Split([',','，'],
        StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries)
        .Select(p => p.StartsWith("./") ? p[2..] : p).Where(p => p.Length > 0).ToArray();

    public Rules(Config cfg)
    {
        included = Entries(cfg.Include).Select(p => p.Trim('/')).Where(p => p.Length > 0).ToArray();
        string path = Path.Combine(cfg.Source, ".gitignore");
        if (File.Exists(path))
            foreach (var line in File.ReadLines(path))
            {
                var s = line.Trim();
                if (s.Length > 0 && !s.StartsWith('#')) Add(".gitignore",s);
            }
        foreach (var dir in Defaults) Add("内置", dir + "/");
        foreach (var text in Entries(cfg.Extra)) Add("额外忽略",text);
        rules.Reverse();
    }

    void Add(string origin, string text)
    {
        bool negate = origin == ".gitignore" && text.StartsWith('!');
        string p = (negate ? text[1..] : text).TrimEnd('/');
        if (p.StartsWith(@"\!") || p.StartsWith(@"\#")) p = p[1..];
        if (p.Length == 0) return;
        var rx = new StringBuilder(p.Contains('/') ? "^" : "(?:^|/)");
        p = p.TrimStart('/');
        for (int i=0; i<p.Length; i++)
        {
            if (p[i]=='*')
            {
                if (i+1 < p.Length && p[i+1]=='*')
                {
                    i++;
                    if (i+1 < p.Length && p[i+1]=='/') { rx.Append("(?:.*/)?"); i++; }
                    else rx.Append(".+");
                }
                else rx.Append("[^/]*");
            }
            else if (p[i]=='?') rx.Append("[^/]");
            else if (p[i]=='[' && p.IndexOf(']',i+1) is int j && j>i+1)
            {
                var section=p[(i+1)..j];
                rx.Append('[').Append(section.StartsWith('!') ? "^" + section[1..] : section).Append(']');
                i=j;
            }
            else rx.Append(Regex.Escape(p[i].ToString()));
        }
        rules.Add(new(origin, text, new Regex(rx.Append('$').ToString(), RegexOptions.CultureInvariant |
            RegexOptions.IgnoreCase, TimeSpan.FromSeconds(1)), text.EndsWith('/'),negate));
    }

    bool Kept(string p) => included.Any(x => p.Equals(x,CI) || p.StartsWith(x + "/",CI) || p.Equals(x+".meta",CI));
    Rule? Match(string p,bool folder,Rule? inherited=null)
    {
        if (Kept(p)) return null;
        if (inherited != null) return inherited;
        foreach (var r in rules)
            if ((!r.Directory || folder) && r.Pattern.IsMatch(p))
                return r.Negated ? null : r;
        return null;
    }

    public bool Skips(string relative)
    {
        string p = relative.Replace('\\','/');
        if (p.Equals(Engine.Pending,CI)) return true;
        if (Kept(p)) return false;
        for (int i=p.IndexOf('/'); i>=0; i=p.IndexOf('/',i+1))
            if (Match(p[..i],true)!=null) return true;
        return Match(p,false)!=null;
    }

    public Scan Read(string source, CancellationToken token)
    {
        var files = new List<Asset>();
        var ignored = new List<Row>();
        void Visit(DirectoryInfo dir, string prefix, Rule? parent)
        {
            foreach (var entry in dir.EnumerateFileSystemInfos())
            {
                token.ThrowIfCancellationRequested();
                bool folder = entry is DirectoryInfo;
                string key = prefix+entry.Name;
                if (key.Equals(Engine.Pending,CI))
                {
                    ignored.Add(new(key,"文件","内置","保留的删除清单"));
                    continue;
                }
                var hit = Match(key,folder,parent);
                if (hit!=null && !(folder && included.Any(x=>x.StartsWith(key+"/",CI))))
                {
                    ignored.Add(new(folder?key+"/":key,folder?"文件夹":"文件",hit.Origin,hit.Text));
                    continue;
                }
                if (entry.Attributes.HasFlag(FileAttributes.ReparsePoint))
                    throw new IOException($"请先忽略或移除工程内的链接路径  {key}");
                if (entry is DirectoryInfo sub) Visit(sub,key+"/",hit);
                else files.Add(new(key.Replace('/',Path.DirectorySeparatorChar), ((FileInfo)entry).Length));
            }
        }
        Visit(new DirectoryInfo(source),"",null);
        return new(files,ignored.OrderBy(x=>x.Kind=="文件夹"?0:1)
            .ThenBy(x=>x.Path,StringComparer.OrdinalIgnoreCase).ToList());
    }
}
