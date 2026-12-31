using System.Runtime.InteropServices;

namespace Mygit;

public record HistoryRow(string At,string Action,string Base,string Latest,string Changes,string Volume,string Time);

/// <summary>Local history is optional. JSON snapshots remain the authority for comparisons.</summary>
public sealed class History : IDisposable
{
    const string SQLite = "winsqlite3.dll";
    const UnmanagedType Utf8=UnmanagedType.LPUTF8Str;
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    delegate int Callback(nint user,int columns,nint values,nint names);
    [DllImport(SQLite, CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_open_v2([MarshalAs(Utf8)]string file,out nint db,int flags,nint vfs);
    [DllImport(SQLite, CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_close(nint db);
    [DllImport(SQLite, CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_exec(nint db,[MarshalAs(Utf8)]string query,Callback? callback,nint data,nint err);
    [DllImport(SQLite, CallingConvention=CallingConvention.Cdecl)]
    static extern nint sqlite3_errmsg(nint db);
    [DllImport(SQLite, CallingConvention=CallingConvention.Cdecl)]
    static extern int sqlite3_busy_timeout(nint db,int ms);
    readonly nint handle;
    public History(string file,bool readOnly=false)
    {
        int result=sqlite3_open_v2(file,out handle,readOnly?1:6,0);
        if (result!=0) { if(handle!=0) sqlite3_close(handle); throw new IOException("无法打开版本记录"); }
        sqlite3_busy_timeout(handle,2000);
    }
    public void Dispose()=>sqlite3_close(handle);
    void Exec(string sql,Callback? callback=null)
    {
        if(sqlite3_exec(handle,sql,callback,0,0)!=0)
            throw new IOException(Marshal.PtrToStringUTF8(sqlite3_errmsg(handle)));
    }
    static string Q(string text)=>"'" + text.Replace("'","''") + "'";
    static string Project(string path)=>Q(Disk.Normalize(path).ToUpperInvariant());
    public void Record(string source, string name, Snapshot? state, string changes, long volume, double seconds)
    {
        string key=Project(source);
        Exec(@"BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS builds(id INTEGER PRIMARY KEY, project TEXT, stamp TEXT, action TEXT,
                base TEXT, latest TEXT, changes TEXT, bytes INTEGER, duration TEXT);
            CREATE TABLE IF NOT EXISTS files(project TEXT,path TEXT,digest TEXT,PRIMARY KEY(project,path)) WITHOUT ROWID;");
        Exec($"INSERT INTO builds(project,stamp,action,base,latest,changes,bytes,duration) VALUES({key},"+
             $"{Q(DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"))},{Q(name)},{Q(state?.BaseVersion??"—")},"+
             $"{Q(state?.LatestVersion??"—")},{Q(changes)},{volume},{Q($"{seconds:0.00} 秒")});");
        Exec($"DELETE FROM files WHERE project={key}");
        if(state!=null)
            foreach(var batch in state.Last.Chunk(256))
                Exec("INSERT INTO files VALUES "+string.Join(",",batch.Select(x=>$"({key},{Q(x.Key)},{Q(x.Value)})")));
        Exec("COMMIT");
    }
    public List<HistoryRow> Read(string source)
    {
        var result=new List<HistoryRow>();
        Exec($"SELECT stamp,action,base,latest,changes,bytes,duration FROM builds WHERE project={Project(source)} ORDER BY id DESC LIMIT 500",
            (_,_,values,_)=>{
                string Get(int i)=>Marshal.PtrToStringUTF8(Marshal.ReadIntPtr(values,i*IntPtr.Size))??"";
                result.Add(new(Get(0),Get(1),Get(2),Get(3),Get(4),
                    long.TryParse(Get(5),out var n)?Disk.Pretty(n):"—",Get(6)));
                return 0;
            });
        return result;
    }
}
