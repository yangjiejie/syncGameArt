using System.Diagnostics;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

if (args.Length != 1 || !File.Exists(args[0]))
    throw new ArgumentException("Expected a published mygit_client.exe path.");

var temp = Directory.CreateTempSubdirectory("mygit-test-");
try
{
    var root = temp.FullName;
    string Folder(string name) => Directory.CreateDirectory(Path.Combine(root, name)).FullName;
    string source = Folder("源工程"), target = Folder("远程工程"), app = Folder("mygit");
    string exe = Path.Combine(app, "mygit_client.exe");
    File.Copy(args[0], exe);
    string output = Path.Combine(app, "输出"), store = Path.Combine(app, "client");
    string snap = Path.Combine(store, "snapshot.json"), pending = Path.Combine(output, "pendingDelList.txt");

    string Run(params string[] arguments) => Invoke(false, arguments);
    void Reject(params string[] arguments) => Invoke(true, arguments);
    string Invoke(bool expectFailure, string[] arguments)
    {
        var start = new ProcessStartInfo(exe)
        {
            WorkingDirectory = app, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
        foreach (var arg in arguments) start.ArgumentList.Add(arg);
        using var process = Process.Start(start) ?? throw new IOException("Cannot start client");
        var stdout = process.StandardOutput.ReadToEndAsync();
        var stderr = process.StandardError.ReadToEndAsync();
        if (!process.WaitForExit(40000))
        {
            process.Kill();
            process.WaitForExit();
            throw new TimeoutException(string.Join(" ", arguments));
        }
        if (process.ExitCode != (expectFailure ? 1 : 0))
            throw new Exception($"{string.Join(" ", arguments)} exited {process.ExitCode}\n{stdout.Result}\n{stderr.Result}");
        return stdout.Result;
    }

    JsonObject Load() => JsonNode.Parse(File.ReadAllText(snap))!.AsObject();
    string Field(string key) => Load()[key]!.GetValue<string>();
    string ReadTarget(string name) => File.ReadAllText(Path.Combine(target, name));
    void Write(string name, string content = "test")
    {
        string path = Path.Combine(source, name);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, content);
    }
    HashSet<string> Files() => Directory.EnumerateFiles(output, "*", SearchOption.AllDirectories)
        .Where(path => path != pending).Select(path => Path.GetRelativePath(output, path).Replace('\\','/')).ToHashSet();

    foreach (var name in new[] { "Assets/Art/model.png", "Assets/Art.meta", "Library/ignore",
             "doc/Combat/entry.txt", "demo.csproj", "Packages/manifest.json", "Packages/private.json", "deep/test.tmp" })
        Write(name);
    Write(".gitignore", "*.csproj\n/doc/*\n/Assets/Art/\n/Assets/Art.meta\n/Packages/*\n!/Packages/manifest.json\n");
    Write("a", "original");
    Write("b", "");
    Run("--base", "--source", source, "--include", "Assets/Art,doc", "--extra", "*.tmp");
    Check(Files().SetEquals(["a", "b", "Assets/Art/model.png", "Assets/Art.meta", "doc/Combat/entry.txt",
        "Packages/manifest.json", ".gitignore"]));
    Check(Field("base_version") == "V1.0" && Run("--versions").Contains("V1.0"));
    Check(Run("--ignored").Contains("demo.csproj"));
    var initial = File.ReadAllBytes(snap);
    Write("a", "new");
    File.Delete(Path.Combine(source, "b"));
    Write("c");
    Check(Run("--preview", "--hot-last").Contains("新增 1"));
    Check(initial.SequenceEqual(File.ReadAllBytes(snap)));
    Run("--hot", "--hot-last");
    Check(Files().SetEquals(["a","c"]) && File.ReadAllText(pending).Trim() == "b");
    Check(Field("latest_version") == "V1.1");

    File.WriteAllText(Path.Combine(target, "a"), "old");
    File.WriteAllText(Path.Combine(target, "b"), "old2");
    Run("--apply", "--target", target);
    Check(ReadTarget("a") == "new" && !File.Exists(Path.Combine(target, "b")) && ReadTarget("c") == "test");
    File.WriteAllText(Path.Combine(target, "c"), "edited");
    Reject("--undo", "--mode", "remote");
    Check(ReadTarget("c") == "edited");
    File.WriteAllText(Path.Combine(target, "c"), "test");
    Run("--undo", "--mode", "remote");
    Check(ReadTarget("a") == "old" && ReadTarget("b") == "old2" && !File.Exists(Path.Combine(target, "c")));

    Write("d");
    Run("--hot", "--hot-last");
    Check(Files().SetEquals(["d"]) && File.ReadAllText(pending) == "");
    Write("e");
    Run("--hot");
    Check(Files().SetEquals(["a","c","d","e"]) && File.ReadAllText(pending).Trim() == "b");
    Check(Field("base_version") == "V1.0" && Field("latest_version") == "V1.3");
    Run("--undo");
    Check(Field("latest_version") == "V1.2");
    Run("--base");
    Check(Field("base_version") == "V2.0");
    Run("--undo");
    Check(Field("base_version") == "V1.0");
    Run("--hot", "--extra", "a,*.tmp");
    Check(!Files().Contains("a") && File.ReadAllText(pending).Trim() == "b");
    var outside = Path.Combine(root, "outside");
    File.WriteAllText(outside, "safe");
    File.WriteAllText(pending, "../outside\n");
    Reject("--apply", "--target", target);
    Check(File.ReadAllText(outside) == "safe");
    var before = File.ReadAllBytes(snap);
    Run("--clean");
    Check(before.SequenceEqual(File.ReadAllBytes(snap)) && Files().Count == 0);
    CheckDatabase(Path.Combine(store, "mygit.db"), Load()["last"]!.AsObject().Count);

    // Older snapshots may only contain the file map.
    File.WriteAllText(snap, "{\"files\":{}}");
    Check(Run("--versions").Contains("V1.0"));
    Run("--hot");
    Check(Field("latest_version") == "V1.1");
    Run("--undo");
    Check(Run("--versions").Contains("V1.0"));
    string other = Folder("另一个工程");
    File.WriteAllText(Path.Combine(other, "a"), "other");
    before = File.ReadAllBytes(snap);
    Reject("--hot", "--source", other);
    Check(before.SequenceEqual(File.ReadAllBytes(snap)));
    Run("--base", "--source", other, "--extra", "*.tmp");
    Check(Files().SetEquals(["a"]) && Field("base_version") == "V1.0");
    Run("--undo");
    Check(Field("source") == source && Run("--versions").Contains("V1.0"));
    var moved = Load();
    moved["baseline_version"] = "V1.1";
    moved["latest_version"] = "V1.1";
    File.WriteAllText(snap, moved.ToJsonString());
    Reject("--hot");
    Check(Run("--preview", "--hot-last").Contains("对比 V1.1"));
    Check(Files().SetEquals(["a"]) && File.ReadAllText(Path.Combine(output, "a")) == "other");

    // Earlier remote backups contained the target path and overwritten files only.
    string backup = Directory.CreateDirectory(Path.Combine(store, "remote_undo", "latest")).FullName;
    File.WriteAllText(Path.Combine(backup, "meta.json"), JsonSerializer.Serialize(new { target }));
    File.WriteAllText(Path.Combine(backup, "a"), "legacy");
    Run("--undo", "--mode", "remote");
    Check(ReadTarget("a") == "legacy");
    Console.WriteLine("PASS: packaging, preview, ignore, restore, versions, SQLite, compatibility, safe paths");
}
finally
{
    if (temp.Parent?.FullName == Path.TrimEndingDirectorySeparator(Path.GetFullPath(Path.GetTempPath()))
        && temp.Name.StartsWith("mygit-test-", StringComparison.Ordinal))
        temp.Delete(recursive: true);
}

static void Check(bool ok, [CallerArgumentExpression(nameof(ok))] string? expression = null)
{
    if (!ok) throw new InvalidOperationException("Check failed: " + expression);
}

static void CheckDatabase(string path, int count)
{
    int result = Sqlite.sqlite3_open_v2(path, out var db, 1, 0); // read only
    try
    {
        Check(result == 0);
        string Scalar(string sql)
        {
            string? value = null;
            Check(Sqlite.sqlite3_exec(db, sql, (_, _, values, _) =>
            {
                value = Marshal.PtrToStringUTF8(Marshal.ReadIntPtr(values));
                return 0;
            }, 0, 0) == 0);
            return value ?? throw new Exception("No result for " + sql);
        }
        Check(Scalar("SELECT count(*) FROM builds") == "8");
        Check(Scalar("SELECT count(*) FROM files") == count.ToString());
        Check(Scalar("PRAGMA integrity_check") == "ok");
    }
    finally { if (db != 0) Sqlite.sqlite3_close(db); }
}

static class Sqlite
{
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)]
    internal delegate int Callback(nint state, int count, nint values, nint names);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    internal static extern int sqlite3_open_v2([MarshalAs(UnmanagedType.LPUTF8Str)] string path, out nint db, int flags, nint vfs);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    internal static extern int sqlite3_close(nint db);
    [DllImport("winsqlite3.dll", CallingConvention = CallingConvention.Cdecl)]
    internal static extern int sqlite3_exec(nint db, [MarshalAs(UnmanagedType.LPUTF8Str)] string sql, Callback callback, nint state, nint error);
}
