namespace ComputerUse;

static class Program
{
    /// <summary>
    /// 最初の引数で役割を選ぶ。
    /// tray はランタイム（runtime/computer_use/connection.py）が起動する窓口で、トレイ・許可・窓の担当と、ユーザーの画面からの管理（Manage.cs）を受け持つ。
    /// work は窓口（Worker.cs）が起動する作業プロセスで、相手のアプリに触れる。固まれば、窓口がこれだけを終わらせる。
    /// child-session は Child Session の表示の窓（View.cs）、hand はその中の操作役（Hand.cs）で、どちらも窓口（ChildSession.cs）が起動する。
    /// stream は配信の合成役（Stage.cs）で、窓口（Streams.cs）が配信のある間だけ起動する。stream child-session は Child Session の取得役（Feeder.cs）で、操作役が起動する。
    /// 操作役が起動する work にだけ、Child Session の番号が付き、マウスとキーの実入力を使える（Input.cs）。
    /// </summary>
    [STAThread]
    static int Main(string[] args)
    {
        ApplicationConfiguration.Initialize();
        switch (args)
        {
            case ["tray", var address]:
                Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);  // 既定では、前面に出るダイアログになる。
                using (var channel = new Channel(address))
                    Application.Run(new Tray(channel));
                return 0;
            case ["child-session", var pipe]:
                try
                {
                    Application.Run(new View(Pipes.Serve(pipe)));
                }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }  // もう開いている。
                return 0;
            case ["hand", var pipe, var session]:
                Hand.Run(pipe, uint.Parse(session));
                return 0;
            case ["work", .. var on]:
                if (on is [var number])
                    Input.Allow(uint.Parse(number));
                Apart(Work.Run);  // UI Automation は、画面を持たないスレッドから使う。
                return 0;
            case ["stream", var pipe]:
                Apart(() => Stage.Run(pipe));
                return 0;
            case ["stream", "child-session", var pipe]:
                Apart(() => Feeder.Run(pipe));
                return 0;
            default:
                return 2;
        }
    }

    /// <summary>画面を持たないスレッドで行い、終わるまで待つ。</summary>
    static void Apart(ThreadStart run)
    {
        var thread = new Thread(run);
        thread.Start();
        thread.Join();
    }
}
