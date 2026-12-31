using System.Text;

namespace ComputerUse.Media;

/// <summary>配信の記録。ランタイムから受け継いだ標準エラーに書くので、ランタイムのログに出る。Console.Error は、違う文字コードで書くので使わない。</summary>
public static class Log
{
    static readonly TextWriter to = TextWriter.Synchronized(new StreamWriter(Console.OpenStandardError(), new UTF8Encoding(false)) { AutoFlush = true });

    public static void Say(string text) => to.WriteLine($"鷺沢システム: 配信: {text}");
}