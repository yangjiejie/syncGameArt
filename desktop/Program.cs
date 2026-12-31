using Avalonia;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Themes.Fluent;
using Avalonia.Styling;
using System.Text;

namespace Mygit;

public static class Program
{
    [STAThread]
    public static int Main(string[] args)
    {
        var engine=new Engine(AppContext.BaseDirectory);
        if (args.Any(x=>x.StartsWith("--"))) return Cli.Run(engine,args);
        try
        {
            return AppBuilder.Configure<App>().UsePlatformDetect()
                .StartWithClassicDesktopLifetime(args);
        }
        catch(Exception e)
        {
            File.AppendAllText(Path.Combine(engine.Root,"mygit_cli.log"),e + Environment.NewLine);
            return 1;
        }
    }
}

public sealed class App : Application
{
    public override void Initialize()
    {
        RequestedThemeVariant=ThemeVariant.Light;
        Styles.Add(new FluentTheme());
    }
    public override void OnFrameworkInitializationCompleted()
    {
        if (ApplicationLifetime is IClassicDesktopStyleApplicationLifetime desktop)
            desktop.MainWindow=new MainWindow();
        base.OnFrameworkInitializationCompleted();
    }
}

static class Cli
{
    public static int Run(Engine engine, string[] args)
    {
        bool Has(string key)=>args.Contains("--"+key);
        string? Get(string key)
        {
            int i=Array.IndexOf(args,"--"+key);
            if(i<0) return null;
            if(i+1>=args.Length || args[i+1].StartsWith("--")) throw new ArgumentException("参数缺少值  "+key);
            return args[i+1];
        }
        void Print(string text)
        {
            Console.WriteLine(text);
            if(!Has("versions") && !Has("ignored") && !Has("help"))
                File.AppendAllText(Path.Combine(engine.Root,"mygit_cli.log"),text+Environment.NewLine);
        }
        try
        {
            Console.OutputEncoding=new UTF8Encoding(false);
            engine.Log=Print;
            if(Has("help")) { Print("mygit --base | --hot [--hot-last] | --preview [--hot-last] | --versions | --ignored | --apply | --undo [--mode remote] | --clean | --open"); return 0; }
            var cfg=engine.LoadConfig();
            cfg=cfg with { Source=Get("source")??cfg.Source,Target=Get("target")??cfg.Target,
                Extra=Get("extra")??cfg.Extra,Include=Get("include")??cfg.Include };
            using var cancel=new CancellationTokenSource();
            if(Has("versions")) Print(engine.State(cfg.Source)?.Describe()??"尚未制作底包");
            else if(Has("ignored"))
            {
                var items=engine.Inspect(cfg,cancel.Token).Ignored;
                int dirs=items.Count(x=>x.Kind=="文件夹");
                Print($"{dirs} 个文件夹    {items.Count-dirs} 个文件");
                foreach(var row in items) Print($"{row.Path}\t{row.Kind}\t{row.Origin}\t{row.Detail}");
            }
            else if(Has("base")||Has("hot")||Has("preview"))
            {
                var result=engine.Package(cfg,Has("base")?Mode.Base:Has("hot-last")?Mode.Incremental:Mode.Full,Has("preview"),cancel.Token);
                if(Has("preview")) foreach(var row in result.Rows) Print($"{row.Kind}  {row.Path}");
            }
            else if(Has("apply")) engine.Apply(cfg,false,cancel.Token);
            else if(Has("undo"))
            {
                if(Get("mode")=="remote") engine.Apply(cfg,true,cancel.Token);
                else engine.UndoMake();
            }
            else if(Has("clean")) engine.Clean();
            else if(Has("open")) engine.OpenOutput();
            else throw new ArgumentException("参数无效，请使用 --help");
            return 0;
        }
        catch(Exception e) { Print("ERR   "+e.Message); return 1; }
    }
}
