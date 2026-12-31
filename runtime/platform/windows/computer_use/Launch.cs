using System.Diagnostics;
using System.Runtime.InteropServices;

namespace ComputerUse;

/// <summary>
/// この実行ファイルを、別の役割で起動する。Windows のタスクを一時的に作って頼むので、子セッションの中でも動かせ、
/// ランタイムが終わっても一緒に終わらされない。管理者の権限は要らない。
/// </summary>
static class Launch
{
    static readonly Lock one = new();

    /// <summary>
    /// mark は、このランタイムのタスクを見分ける名前。途中で落ちて残ったものがあれば、先に消す。
    /// 起動できなければ IOException。サインインの直後は、中のログオンが終わるまで断られる。
    /// </summary>
    public static void Start(string mark, uint session, params string[] arguments)
    {
        try
        {
            Run(mark, session, arguments);
        }
        catch (Exception error) when (error is ArgumentException or COMException or UnauthorizedAccessException)  // タスク スケジューラの答えは、番号ごとに違う例外になる。
        {
            throw new IOException(error.Message, error);
        }
    }

    static void Run(string mark, uint session, string[] arguments)
    {
        using var alone = one.EnterScope();
        const int Logon = 3, ByNumber = 4, Create = 2, Running = 4;  // TASK_LOGON_INTERACTIVE_TOKEN、TASK_RUN_USE_SESSION_ID、TASK_CREATE、TASK_STATE_RUNNING
        dynamic service = Activator.CreateInstance(Type.GetTypeFromProgID("Schedule.Service")!)!;
        service.Connect();
        var folder = service.GetFolder("\\");
        foreach (var old in folder.GetTasks(0))
            if (((string)old.Name).StartsWith(mark + " "))
                folder.DeleteTask(old.Name, 0);
        var task = service.NewTask(0);
        task.Settings.DisallowStartIfOnBatteries = false;
        task.Settings.StopIfGoingOnBatteries = false;
        task.Settings.ExecutionTimeLimit = "PT0S";  // 既定では 3 日で終わらされる。
        task.Settings.Priority = 5;  // 既定では、中で起動したアプリまで遅くなる。
        var action = task.Actions.Create(0);
        action.Path = Environment.ProcessPath;
        action.Arguments = string.Join(' ', arguments);  // 空白を含むものは渡さない。
        var name = $"{mark} {Guid.NewGuid():N}";
        var made = folder.RegisterTaskDefinition(name, task, Create, null, null, Logon);
        try
        {
            var run = made.RunEx(null, ByNumber, (int)session, null);
            for (var clock = Stopwatch.StartNew(); clock.ElapsedMilliseconds < 5000 && (int)run.State != Running; Thread.Sleep(50))
                try
                {
                    run.Refresh();
                }
                catch (Exception)  // すぐに終わった。
                {
                    break;
                }
        }
        finally
        {
            folder.DeleteTask(name, 0);  // 動き始めたものは、続く。
        }
    }
}
