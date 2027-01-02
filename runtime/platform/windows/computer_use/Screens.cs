using System.Text.Json;

namespace ComputerUse;

/// <summary>窓のある画面。ユーザーの画面（Here）と Child Session（ChildSession.cs）があり、許可と担当（Desk.cs）はどちらも同じに扱う。</summary>
interface IScreen
{
    /// <summary>今ある窓。手前から順。</summary>
    List<Sight> Look();

    /// <summary>この画面の窓に触れる作業役。会話ごとに作る。</summary>
    Doer Worker();

    /// <summary>作業役が、操作の位置と種類を知らせた。どのスレッドからも起きる。作業の途中なので、受ける側はすぐに戻る。</summary>
    event Action<Mark>? Marked;
}

/// <summary>触れる窓。Scope は部品を調べてよい窓、From はこの窓を開いた窓を、近い順に大元まで。どちらも窓口（Desk.cs）が、担当と同じ基準で決める。</summary>
sealed record Target(long Window, long[] Scope, long[] From);

/// <summary>窓に触れる作業役。Dispose すると、途中の処理も止める。</summary>
abstract class Doer : IDisposable
{
    const int Queue = 5000;  // 前の処理を待つ時間（ミリ秒）

    readonly Lock turn = new();
    volatile bool closed;

    protected bool Closed => closed;

    /// <summary>1 つの処理の期限（ミリ秒）。</summary>
    public virtual int Within(string operation, JsonElement given) => Usual(operation, given);

    /// <summary>作業プロセスの期限（ミリ秒）。待つ指定があれば、その分を足す。</summary>
    protected static int Usual(string operation, JsonElement given) => 12000 + new Given(given).Number("timeout_ms", operation == "wait" ? Given.Wait : new Given(given).Flag("still") ? Given.Still : 0);

    /// <summary>この会話の順番を取って行う。調べてから実行するまでの間に、同じ会話の別の要求を挟ませない。止められたら、順番を待っていた分も断る。</summary>
    public T InTurn<T>(Func<T> work)
    {
        if (!turn.TryEnter(Queue))
            throw new Refused("busy");
        try
        {
            return closed ? throw new Refused("stopped") : work();
        }
        finally
        {
            turn.Exit();
        }
    }

    /// <summary>作業プロセスの応答を、そのまま返す。InTurn の中で呼ぶ。</summary>
    public abstract JsonElement Ask(string operation, Target target, JsonElement given);

    public virtual void Dispose() => closed = true;
}

/// <summary>ユーザーの画面。マウスとキーの実入力は、ここでは行わない（Input.cs）。</summary>
sealed class Here : IScreen
{
    readonly Sights sights = new();

    public List<Sight> Look() => sights.Look();
    public Doer Worker() => new Worker("work", mark => Marked?.Invoke(mark.Deserialize<Mark>()!));
    public event Action<Mark>? Marked;
}
