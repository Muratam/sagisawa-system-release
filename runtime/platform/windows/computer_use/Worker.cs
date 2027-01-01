using System.Diagnostics;
using System.Text.Json;
using Microsoft.Win32.SafeHandles;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.System.JobObjects;

namespace ComputerUse;

/// <summary>
/// 作業プロセス（Work.cs）を、会話ごとに 1 つ動かす。期限を過ぎたら、そのプロセスだけを終わらせる。
/// トレイ・本人の画面からの管理・ほかの会話の作業は、相手のアプリが固まっても続く。arguments は、作業プロセスの役割（Program.cs）。
/// marked には、作業の途中で届いた操作の位置と種類（Mark）を渡す。すぐに戻ること。
/// </summary>
sealed class Worker(string arguments, Action<JsonElement> marked) : Doer
{
    readonly Lock guard = new();  // process と、止められたかを守る。
    Process? process;

    /// <summary>途中で終わらせたときは、相手に送り始めていたかで、していないか不明かを分ける。</summary>
    public override JsonElement Ask(string operation, Target target, JsonElement given, string? approved)
    {
        var running = Running();
        using var due = new System.Threading.Timer(_ => Kill(running), null, Within(given), Timeout.Infinite);
        var clock = Stopwatch.StartNew();
        JsonElement? answer = null;
        var begun = false;
        try
        {
            running.StandardInput.WriteLine(JsonSerializer.Serialize(new { operation, target, given, approved }));
            while (answer is null && running.StandardOutput.ReadLine() is { } line)
                if (line == Work.Begun)
                    begun = true;
                else if (JsonDocument.Parse(line).RootElement is var said && said.TryGetProperty("mark", out var mark))
                    marked(mark);
                else
                    answer = said;
        }
        catch (IOException) { }  // 終わらせた。
        if (answer is not { } found)
        {
            Stop();
            throw new Refused(Closed ? "stopped" : clock.ElapsedMilliseconds >= Within(given) ? "stuck" : "failed", outcome: begun ? Outcome.Unknown : Outcome.Stopped);
        }
        return Reply.Open(found);
    }

    Process Running()
    {
        lock (guard)
        {
            if (Closed)
                throw new Refused("stopped");
            return process ??= Job.Add(Process.Start(new ProcessStartInfo(Environment.ProcessPath!, arguments)
            {
                RedirectStandardInput = true, RedirectStandardOutput = true, StandardInputEncoding = new System.Text.UTF8Encoding(false), StandardOutputEncoding = System.Text.Encoding.UTF8,
            })!);
        }
    }

    static void Kill(Process process)
    {
        try
        {
            process.Kill();
        }
        catch (InvalidOperationException) { }  // もう終わっている。
    }

    void Stop()
    {
        lock (guard)
        {
            if (process is null)
                return;
            Kill(process);
            process.WaitForExit(1000);  // 実入力の途中なら、この後で離す（Hand.cs）。
            process.Dispose();
            process = null;
        }
    }

    public override void Dispose()
    {
        lock (guard)
            base.Dispose();
        Stop();
    }
}

/// <summary>作業プロセスの入れ物。起動した側が落ちると、Windows が中も終わらせる。残ると、長い入力を誰も止められない。</summary>
static class Job
{
    static readonly SafeFileHandle job = Make();

    static unsafe SafeFileHandle Make()
    {
        var made = PInvoke.CreateJobObject(null, null);
        var limits = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        PInvoke.SetInformationJobObject((HANDLE)made.DangerousGetHandle(), JOBOBJECTINFOCLASS.JobObjectExtendedLimitInformation, &limits, (uint)sizeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
        return made;
    }

    public static Process Add(Process process)
    {
        PInvoke.AssignProcessToJobObject(job, process.SafeHandle);
        return process;
    }
}
