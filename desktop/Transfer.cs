using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;

namespace Mygit;

public record Asset(string Key, long Size);
public record Meter(string Step, int Done, int Total, long Bytes, long Size, double Rate);

internal static unsafe class Transfer
{
    // Mirrors the x64 ABI in native/native.cpp. Null destination = digest only.
    [StructLayout(LayoutKind.Sequential)]
    struct Job
    {
        public nint Source, Target;
        public long Size;
        public fixed byte Digest[16];
        public uint Error;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct Counters { public long Bytes; public int Done, Cancel; }

    [DllImport("MygitTransfer", EntryPoint = "copy_and_hash", ExactSpelling = true)]
    static extern uint Copy(Job* jobs, uint count, uint workers, uint chunk, uint flags, Counters* counters);

    public static Dictionary<string,string> Run(string source, string? destination, IReadOnlyList<Asset> files,
        string phase, Action<Meter> progress, CancellationToken token, int workers)
    {
        token.ThrowIfCancellationRequested();
        var hashes = new Dictionary<string,string>(files.Count, StringComparer.OrdinalIgnoreCase);
        if (files.Count == 0) return hashes;
        // Start the biggest jobs early while keeping smaller sibling files together.
        if (workers>1 && files.Count>workers)
            files=files.OrderByDescending(f=>f.Size>=16*1024*1024 ? f.Size : 0).ToArray();
        long total = files.Sum(x => x.Size);
        var counters = new Counters[1];
        var jobs = new Job[files.Count];
        var time = Stopwatch.StartNew();
        void Tick()
        {
            long bytes = Volatile.Read(ref counters[0].Bytes);
            progress(new(phase, Volatile.Read(ref counters[0].Done), files.Count, bytes, total,
                bytes / Math.Max(0.1, time.Elapsed.TotalSeconds)));
        }
        Tick();
        try
        {
            for (int i = 0; i < jobs.Length; i++)
            {
                var name = files[i].Key;
                jobs[i].Size = files[i].Size;
                jobs[i].Source = Marshal.StringToCoTaskMemUni(WinPath(Path.Combine(source, name)));
                if (destination != null)
                    jobs[i].Target = Marshal.StringToCoTaskMemUni(WinPath(Path.Combine(destination, name)));
            }
            using var cancel = token.Register(() => Volatile.Write(ref counters[0].Cancel, 1));
            uint code;
            using (var timer = new Timer(_ => Tick(), null, 150, 150))
            fixed (Job* input = jobs)
            fixed (Counters* state = counters)
                code = Copy(input, (uint)jobs.Length, (uint)Math.Clamp(workers, 1, Math.Min(64, jobs.Length)),
                            1024 * 1024, 11, state);
            token.ThrowIfCancellationRequested();
            if (code != 0 || counters[0].Done != jobs.Length)
            {
                int index = Array.FindIndex(jobs, j => j.Error != 0);
                var reason = code == 1006 ? "读写期间源文件发生变化，请重试" : new Win32Exception((int)code).Message;
                throw new IOException($"{phase}失败  {(index < 0 ? "" : files[index].Key)}  {reason} (0x{code:X})");
            }
            for (int i = 0; i < jobs.Length; i++)
            {
                fixed (byte* p = jobs[i].Digest)
                    hashes.Add(files[i].Key, Convert.ToHexStringLower(new ReadOnlySpan<byte>(p,16)));
            }
            Tick();
            return hashes;
        }
        finally
        {
            foreach (var job in jobs)
            {
                Marshal.FreeCoTaskMem(job.Source);
                Marshal.FreeCoTaskMem(job.Target);
            }
        }
    }

    static string WinPath(string p) => p.Length < 248 || p.StartsWith(@"\\?\") ? p
        : p.StartsWith(@"\\") ? @"\\?\UNC\" + p[2..] : @"\\?\" + p;
}
