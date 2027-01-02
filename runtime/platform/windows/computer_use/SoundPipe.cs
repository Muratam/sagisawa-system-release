using System.Collections.Concurrent;
using System.IO.Pipes;
using System.Runtime.InteropServices;

namespace ComputerUse;

/// <summary>
/// Child Session の取得役から合成役へ、音だけを送る片方向のパイプ。1 個は、音の元のプロセス、続く音のバイト数、音。0 バイトなら、ためた分を捨てる合図。
/// 電文のパイプ（Pipes）は、両方向に使えるように非同期で開くので、読み書きが .NET の共用のスレッドを待ち、負荷が高いと 1 秒近く遅れる。音は待てないので分ける。
/// </summary>
static class SoundPipe
{
    /// <summary>電文のパイプの名前から決まる、音のパイプの名前。</summary>
    static string Name(string pipe) => pipe + "-sound";

    /// <summary>受け取る側。電文のパイプの名前を相手に知らせる前に作る。</summary>
    public static NamedPipeServerStream Serve(string pipe) => new(Name(pipe), PipeDirection.In, 1, PipeTransmissionMode.Byte, PipeOptions.CurrentUserOnly, 65536, 0);

    /// <summary>切れるまで受け取る。heard に渡す音が null なら、ためた分を捨てる。</summary>
    public static void Read(NamedPipeServerStream server, Action<uint, float[]?> heard)
    {
        try
        {
            using var reader = new BinaryReader(server);
            server.WaitForConnection();
            while (true)
            {
                var (process, size) = (reader.ReadUInt32(), reader.ReadInt32());
                heard(process, size == 0 ? null : MemoryMarshal.Cast<byte, float>(reader.ReadBytes(size)).ToArray());
            }
        }
        catch (Exception error) when (Pipes.Cut(error) || error is InvalidOperationException) { }  // 取得役が終わった。
    }

    /// <summary>送る側。音を取るスレッドを、パイプの書き込みで待たせない。待たせると、Windows の側があふれて音が抜ける。</summary>
    public sealed class Sender : IDisposable
    {
        const int Most = 1000;  // ためる個数の上限。1 つのアプリで 10 秒分

        readonly NamedPipeClientStream stream;
        readonly BlockingCollection<byte[]> outgoing = new(Most);

        Sender(NamedPipeClientStream stream)
        {
            this.stream = stream;
            new Thread(Write) { IsBackground = true, Priority = ThreadPriority.AboveNormal }.Start();
        }

        /// <summary>電文のパイプより先につなぐ。合成役が終わっていれば null。</summary>
        public static Sender? Connect(string pipe)
        {
            var stream = new NamedPipeClientStream(".", Name(pipe), PipeDirection.Out, PipeOptions.CurrentUserOnly);
            try
            {
                stream.Connect(10000);
                return new(stream);
            }
            catch (Exception error) when (error is TimeoutException or IOException or UnauthorizedAccessException)
            {
                stream.Dispose();
                return null;
            }
        }

        /// <summary>あふれたら、新しい分を捨てる。</summary>
        public void Send(uint process, ReadOnlySpan<float> samples) => outgoing.TryAdd(Pack(process, MemoryMarshal.AsBytes(samples)));

        /// <summary>送った分のうち、まだ流していない分を捨てさせる。伝えられなければ、流させないように切る。</summary>
        public void Hush(uint process)
        {
            if (!outgoing.TryAdd(Pack(process, [])))
                stream.Dispose();
        }

        static byte[] Pack(uint process, ReadOnlySpan<byte> samples)
        {
            var made = new byte[8 + samples.Length];
            BitConverter.TryWriteBytes(made, process);
            BitConverter.TryWriteBytes(made.AsSpan(4), samples.Length);
            samples.CopyTo(made.AsSpan(8));
            return made;
        }

        void Write()
        {
            try
            {
                foreach (var each in outgoing.GetConsumingEnumerable())
                    stream.Write(each);
            }
            catch (Exception error) when (Pipes.Cut(error)) { }  // 合成役が終わった。電文を読む側が気づく。
        }

        public void Dispose() => stream.Dispose();
    }
}
