namespace ComputerUse;

static class Program
{
    /// <summary>
    /// 最初の引数で役割を選ぶ。
    /// tray はランタイム（runtime/computer_use/connection.py）が起動する窓口で、トレイ・許可・窓の担当を受け持つ。
    /// work は窓口（Worker.cs）が起動する作業プロセスで、相手のアプリに触れる。固まれば、窓口がこれだけを終わらせる。
    /// back は裏の画面の表示の窓（View.cs）、hand はその中の操作役（Hand.cs）で、どちらも窓口（Back.cs）が起動する。
    /// 操作役が起動する work にだけ、裏の画面の番号が付き、マウスとキーの実入力を使える（Input.cs）。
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
            case ["back", var pipe]:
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
                // UI Automation は、画面を持たないスレッドから使う。
                var work = new Thread(Work.Run);
                work.Start();
                work.Join();
                return 0;
            default:
                return 2;
        }
    }
}
