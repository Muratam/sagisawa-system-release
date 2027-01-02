using System.Text.Json;
using Windows.Win32.Foundation;

namespace ComputerUse;

/// <summary>
/// 作業プロセス。相手のアプリに触れて止まり得る処理だけを、頼まれた順に 1 つずつ行う。
/// 許可と担当はここでは確かめない。窓口（Desk.cs）が確かめた窓だけが、標準入力から 1 行の JSON で届く。
/// Child Session の中では、マウスとキーの実入力も行う（Input.cs）。
/// 相手を変える操作では、変える直前に Begun の行を先に返す。途中で終わらされたとき、窓口は、届いたかもしれないかをこれで見分ける。
/// 操作の位置と種類（Mark.cs）も、応答の前に 1 行ずつ知らせる。
/// </summary>
static class Work
{
    public const string Begun = "begun";

    public static void Run()
    {
        using var input = new StreamReader(Console.OpenStandardInput());
        using var output = Console.OpenStandardOutput();
        var elements = new Lazy<Elements>(() => new Elements(mark => Send(JsonSerializer.SerializeToUtf8Bytes(new { mark }))));
        void Send(byte[] line)
        {
            output.Write([.. line, (byte)'\n']);
            output.Flush();
        }
        while (input.ReadLine() is { } line)
        {
            var order = JsonDocument.Parse(line).RootElement;
            object answer;
            try
            {
                answer = new { result = Answer(order.GetProperty("operation").GetString()!, order.GetProperty("target").Deserialize<Target>()!, new Given(order.GetProperty("given")), elements, () => Send([.. Begun.Select(each => (byte)each)])) };
            }
            catch (Refused refused)
            {
                answer = new { error = refused.Message, more = refused.More, state = refused.Outcome };
            }
            Send(JsonSerializer.SerializeToUtf8Bytes(answer));
        }
    }

    static object Answer(string operation, Target target, Given given, Lazy<Elements> elements, Action begin)
    {
        var window = (HWND)(nint)target.Window;
        if (operation == "screenshot")
            return Capture.Take(window, given.Area(), given.Number("zoom", 1), given.Flag("still"), given.Number("timeout_ms", Given.Still));
        elements.Value.Aim(target);
        return operation switch
        {
            "snapshot" => elements.Value.List(window, given.Text("ref"), given.Text("role"), given.Text("name"), given.Text("id"), given.Number("offset", 0), given.Number("limit", 200)),
            "find" => elements.Value.Search(window, given.Text("role"), given.Text("name"), given.Text("id"), given.Number("offset", 0), given.Number("limit", 50)),
            "wait" => elements.Value.Wait(window, given.Text("until") ?? "visible", given.Text("role"), given.Text("name"), given.Text("id"), given.Number("timeout_ms", Given.Wait)),
            "text" => elements.Value.Read(window, given.Text("ref")!, given.Number("offset", 0), given.Number("limit", 10000)),
            _ when Elements.Acts.Contains(operation) => elements.Value.Act(operation, window, given, begin),
            _ when Elements.Touches.Contains(operation) => elements.Value.Touch(operation, window, given, begin),
            _ => throw new Refused("unknown"),
        };
    }
}

/// <summary>会話が渡した引数。形と範囲は、ランタイム（runtime/computer_use/operations.py）が確かめている。</summary>
readonly struct Given(JsonElement given)
{
    public const int Still = 3000;  // 描画が落ち着くのを待つ時間の既定（ミリ秒）
    public const int Wait = 10000;  // wait の条件がそろうのを待つ時間の既定（ミリ秒）

    public string? Text(string name) => given.TryGetProperty(name, out var found) ? found.GetString() : null;
    public int Number(string name, int missing) => given.TryGetProperty(name, out var found) ? found.GetInt32() : missing;
    public bool Flag(string name, bool missing = false) => given.TryGetProperty(name, out var found) ? found.GetBoolean() : missing;
    public string[] List(string name) => given.TryGetProperty(name, out var found) ? [.. found.EnumerateArray().Select(each => each.GetString()!)] : [];

    /// <summary>窓の中の点。inside があれば、その項目の中から読む。</summary>
    public Point Point(string? inside = null) => inside is null ? new(Number("x", 0), Number("y", 0)) : new Given(given.GetProperty(inside)).Point();

    /// <summary>窓の中の範囲。inside があれば、その項目の中から読む。指定がなければ null。</summary>
    public Rectangle? Area(string? inside = null) => inside is null
        ? given.TryGetProperty("width", out _) ? new(Number("x", 0), Number("y", 0), Number("width", 0), Number("height", 0)) : null
        : given.TryGetProperty(inside, out var found) ? new Given(found).Area() : null;
}
