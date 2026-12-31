// Included only by -p:MygitChecks=true. Run in an isolated bin directory.
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.Media.Imaging;

namespace Mygit;
public sealed partial class MainWindow
{
    async void WindowChecks()
    {
        var dir=AppContext.BaseDirectory;
        if(!File.Exists(Path.Combine(dir,"allow-ui-checks"))) {Close(); return;}
        void Assert(bool ok,string message){if(!ok) throw new Exception(message);}
        async Task Wait(Func<bool> f)
        {
            for(int i=0;i<300;i++){await Task.Delay(50);if(f())return;}
            throw new Exception("Timeout "+Status.Text);
        }
        async Task Grab(string name)
        {
            await Task.Delay(200);
            using var image=new RenderTargetBitmap(new PixelSize((int)Bounds.Width,(int)Bounds.Height));
            image.Render(this);
            image.Save(Path.Combine(dir,name+".png"));
        }
        void Click(Button button)=>button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        try
        {
            await Wait(()=>scan!=null && refreshToken==null);
            await Grab("main");
            Assert(state?.LatestVersion=="V1.1","version");
            int original=scan!.Ignored.Count;
            Assert(!scan.Ignored.Any(x=>x.Path.StartsWith("doc/")),"doc must be initially kept");
            Click(KeepTab);
            Rows.SelectedItem=shown.First(r=>r.Path=="doc");
            await Grab("kept");
            Click(RemoveKeep);
            await Wait(()=>refreshToken==null && scan!.Ignored.Count>original);
            Click(IgnoredTab);
            Search.Text="doc/";
            await Wait(()=>shown.Any(r=>r.Path=="doc/Combat/"));
            Rows.SelectedItem=shown.First(r=>r.Path=="doc/Combat/");
            await Grab("ignore");
            Click(ParentBtn);
            await Wait(()=>refreshToken==null && scan!.Ignored.Count==original);
            Assert(engine.LoadConfig().Include.Contains("doc"),"save doc");
            Search.Text="";
            Click(Settings);
            await Grab("settings");
            Click(Settings);
            Width=950;Height=647;
            await Task.Delay(400);
            await Grab("small");
            Click(PreviewDelta);
            await Wait(()=>task!=null);
            Click(Cancel);
            await Wait(()=>task==null);
            Assert(Status.Text!.Contains("取消"),"cancel "+Status.Text);
            await Task.Delay(350);
            Click(PreviewFull);
            await Wait(()=>preview!=null);
            Assert(previewMode==Mode.Full,"preview mode");
            await Grab("preview");
            Click(RemoteNav);
            await Wait(()=>refreshToken==null);
            Assert(LogView.Text=="","build log leaked into remote tab");
            await Grab("remote");
            Click(HistoryNav);
            await Wait(()=>refreshToken==null);
            await Grab("history");
            File.WriteAllText(Path.Combine(dir,"ui-result.txt"),"PASS");
        }
        catch(Exception e){File.WriteAllText(Path.Combine(dir,"ui-result.txt"),e.ToString());}
        finally {Close();}
    }
}
