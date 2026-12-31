using System.Runtime.InteropServices;
using System.Runtime.InteropServices.Marshalling;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Media.Audio;
using Windows.Win32.System.Com;
using Windows.Win32.System.Com.StructuredStorage;
using Windows.Win32.System.Diagnostics.ToolHelp;

namespace ComputerUse.Media;

[GeneratedComInterface, Guid("41D949AB-9862-444A-80F6-C261334DA5EB")]
partial interface ICompleted  // IActivateAudioInterfaceCompletionHandler
{
    void ActivateCompleted(nint operation);
}

[GeneratedComInterface, Guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")]
partial interface IAgile { }  // IAgileObject。どのスレッドから呼ばれてもよいという印。なければ、開始を断られる。

[GeneratedComClass]
sealed partial class Completed : ICompleted, IAgile
{
    public readonly ManualResetEventSlim Done = new();
    public void ActivateCompleted(nint operation) => Done.Set();
}

/// <summary>
/// 1 つのプロセスと、その直接の子の音を取り続ける。Windows の決まりで、子の分だけを除くことも、孫の分を入れることもできない。同じ画面（セッション）のプロセスだけを取れる。
/// 相手が鳴らしていない間も、終わった後も、無音が届く。
/// </summary>
public sealed unsafe class Loopback : IDisposable
{
    public delegate void Hearing(ReadOnlySpan<float> samples);

    readonly Com<IAudioClient> client;
    readonly Com<IAudioCaptureClient> capture;
    readonly AutoResetEvent ready = new(false);
    readonly Hearing heard;
    readonly Thread thread;
    volatile bool ended;

    /// <summary>heard には、48kHz・2 チャンネルの音を、専用のスレッドから 10 ミリ秒ごとに渡す。負荷が高いと、Windows が知らせずに飛ばすことがある。その分は無音で埋める。</summary>
    public Loopback(uint process, Hearing heard)
    {
        this.heard = heard;
        client = Open(process);
        client.P->SetEventHandle(new HANDLE(ready.SafeWaitHandle.DangerousGetHandle()));
        capture = Com.Make<IAudioCaptureClient>((id, found) => client.P->GetService(id, found));
        client.P->Start();
        thread = new Thread(Run) { IsBackground = true, Priority = ThreadPriority.AboveNormal };
        thread.Start();
    }

    static Com<IAudioClient> Open(uint process)
    {
        var given = new AUDIOCLIENT_ACTIVATION_PARAMS { ActivationType = AUDIOCLIENT_ACTIVATION_TYPE.AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK };
        given.Anonymous.ProcessLoopbackParams = new() { TargetProcessId = process, ProcessLoopbackMode = PROCESS_LOOPBACK_MODE.PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE };
        const long Blob = 65;  // VT_BLOB
        var packed = stackalloc long[3] { Blob, sizeof(AUDIOCLIENT_ACTIVATION_PARAMS), (long)&given };  // PROPVARIANT
        var completed = new Completed();
        var wrapped = new StrategyBasedComWrappers().GetOrCreateComInterfaceForObject(completed, CreateComInterfaceFlags.None);
        using var handler = Com.As<IActivateAudioInterfaceCompletionHandler>((void*)wrapped);
        Marshal.Release(wrapped);
        var id = typeof(IAudioClient).GUID;
        IActivateAudioInterfaceAsyncOperation* started;
        fixed (char* path = PInvoke.VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK)
            PInvoke.ActivateAudioInterfaceAsync(path, &id, (PROPVARIANT*)packed, handler, &started).ThrowOnFailure();
        using var operation = new Com<IActivateAudioInterfaceAsyncOperation>(started);
        if (!completed.Done.Wait(5000))
            throw new TimeoutException();
        HRESULT result;
        IUnknown* found;
        started->GetActivateResult(&result, &found);
        result.ThrowOnFailure();
        using var made = new Com<IUnknown>(found);
        var client = made.As<IAudioClient>();
        const int Channels = 2, Bytes = sizeof(float) * Channels;
        var format = new WAVEFORMATEX { wFormatTag = 3, nChannels = Channels, nSamplesPerSec = SoundBuffer.Rate, wBitsPerSample = 32, nBlockAlign = Bytes, nAvgBytesPerSec = SoundBuffer.Rate * Bytes };  // 3 は、小数（WAVE_FORMAT_IEEE_FLOAT）
        client.P->Initialize(AUDCLNT_SHAREMODE.AUDCLNT_SHAREMODE_SHARED, PInvoke.AUDCLNT_STREAMFLAGS_LOOPBACK | PInvoke.AUDCLNT_STREAMFLAGS_EVENTCALLBACK, 0, 0, &format, null);
        return client;
    }

    void Run()
    {
        const uint Silent = 2;  // AUDCLNT_BUFFERFLAGS_SILENT
        const ulong Second = 10_000_000, Slack = Second / 200;  // 取った時刻の単位（1 秒）と、飛んだとみなすずれ（5 ミリ秒）
        var silence = new float[SoundBuffer.Rate * 2];  // 1 秒分
        var due = ulong.MaxValue;  // 次に届くはずの時刻
        try
        {
            while (!ended)
            {
                ready.WaitOne(100);
                while (true)
                {
                    uint next;
                    capture.P->GetNextPacketSize(&next);
                    if (next == 0 || ended)
                        break;
                    byte* data;
                    uint count, flags;
                    ulong time;
                    capture.P->GetBuffer(&data, &count, &flags, null, &time);
                    if (due < time && time - due > Slack)
                        heard(silence.AsSpan(0, (int)Math.Min((time - due) * SoundBuffer.Rate / Second, SoundBuffer.Rate) * 2));
                    due = time + count * Second / SoundBuffer.Rate;
                    var size = (int)count * 2;
                    heard((flags & Silent) == 0 ? new(data, size) : silence.AsSpan(0, Math.Min(size, silence.Length)));
                    capture.P->ReleaseBuffer(count);
                }
            }
        }
        catch (Exception)  // 音の仕組みが止まった。番号ごとに違う例外になる。
        {
            Broken = true;
        }
    }

    /// <summary>もう届かない。開き直すしかない。</summary>
    public bool Broken { get; private set; }

    public void Dispose()
    {
        ended = true;
        ready.Set();
        thread.Join();
        capture.Dispose();
        client.Dispose();
        ready.Dispose();
    }
}

[GeneratedComInterface, Guid("641DD20B-4D41-49CC-ABA3-174B9477BB08")]
partial interface IOpened  // IAudioSessionNotification
{
    void OnSessionCreated(nint session);
}

[GeneratedComClass]
sealed partial class Opened(Action told) : IOpened, IAgile
{
    public void OnSessionCreated(nint session) => told();
}

/// <summary>
/// 音のセッションを持つプロセス。すべての出力先を見る。Loopback は、どの出力先の音も取るため。
/// アプリは、音を出す前にセッションを開く。opened は、開いたらすぐに、別のスレッドから呼ぶ。
/// </summary>
public sealed unsafe class Speakers(Action opened) : IDisposable
{
    const int Fresh = 2000;  // 出力先が増減していないかを調べる間隔（ミリ秒）

    readonly Com<IMMDeviceEnumerator> all = Com.Make<IMMDeviceEnumerator>((id, found) =>
    {
        var kind = typeof(MMDeviceEnumerator).GUID;
        PInvoke.CoCreateInstance(&kind, null, CLSCTX.CLSCTX_ALL, id, found).ThrowOnFailure();
    });
    readonly Dictionary<string, (Com<IAudioSessionManager2> Manager, Com<IAudioSessionNotification> Notice)> devices = [];
    long listed = -Fresh;

    /// <summary>まだ終わっていないセッションの持ち主。鳴っていない間も含む。</summary>
    public HashSet<uint> Look()
    {
        if (Environment.TickCount64 - listed >= Fresh)
            List();
        var found = new HashSet<uint>();
        foreach (var (manager, _) in devices.Values)
        {
            using var sessions = new Com<IAudioSessionEnumerator>(manager.P->GetSessionEnumerator());
            int count;
            sessions.P->GetCount(&count);
            for (var each = 0; each < count; each++)
            {
                IAudioSessionControl* made;
                sessions.P->GetSession(each, &made);
                using var session = new Com<IAudioSessionControl>(made);
                AudioSessionState state;
                made->GetState(&state);
                if (state == AudioSessionState.AudioSessionStateExpired)
                    continue;
                using var more = session.As<IAudioSessionControl2>();
                uint process;
                more.P->GetProcessId(&process);
                found.Add(process);
            }
        }
        return found;
    }

    void List()
    {
        IMMDeviceCollection* made;
        all.P->EnumAudioEndpoints(EDataFlow.eRender, DEVICE_STATE.DEVICE_STATE_ACTIVE, &made);
        using var found = new Com<IMMDeviceCollection>(made);
        uint count;
        found.P->GetCount(&count);
        var names = new HashSet<string>();
        for (uint each = 0; each < count; each++)
        {
            IMMDevice* one;
            found.P->Item(each, &one);
            using var device = new Com<IMMDevice>(one);
            PWSTR text;
            one->GetId(&text);
            var name = text.ToString();
            PInvoke.CoTaskMemFree(text.Value);
            names.Add(name);
            if (devices.ContainsKey(name))
                continue;
            var manager = Com.Make<IAudioSessionManager2>((id, into) => device.P->Activate(id, CLSCTX.CLSCTX_ALL, null, into));
            var wrapped = new StrategyBasedComWrappers().GetOrCreateComInterfaceForObject(new Opened(opened), CreateComInterfaceFlags.None);
            var notice = Com.As<IAudioSessionNotification>((void*)wrapped);
            Marshal.Release(wrapped);
            manager.P->RegisterSessionNotification(notice);  // 続けて Look が一覧を求める。1 度は求めないと、知らせが届かない。
            devices[name] = (manager, notice);
        }
        foreach (var gone in devices.Keys.Where(each => !names.Contains(each)).ToList())
            Drop(gone);
        listed = Environment.TickCount64;
    }

    void Drop(string name)
    {
        devices.Remove(name, out var found);
        try
        {
            found.Manager.P->UnregisterSessionNotification(found.Notice);
        }
        catch (Exception) { }  // 出力先がもうない。番号ごとに違う例外になる。
        found.Notice.Dispose();
        found.Manager.Dispose();
    }

    public void Dispose()
    {
        foreach (var each in devices.Keys.ToList())
            Drop(each);
        all.Dispose();
    }
}

public static unsafe class Family
{
    /// <summary>動いているプロセスと、その親。</summary>
    public static Dictionary<uint, uint> Parents()
    {
        var found = new Dictionary<uint, uint>();
        var shot = PInvoke.CreateToolhelp32Snapshot(CREATE_TOOLHELP_SNAPSHOT_FLAGS.TH32CS_SNAPPROCESS, 0);
        var entry = new PROCESSENTRY32W { dwSize = (uint)sizeof(PROCESSENTRY32W) };
        for (var more = PInvoke.Process32FirstW(shot, &entry); more; more = PInvoke.Process32NextW(shot, &entry))
            found[entry.th32ProcessID] = entry.th32ParentProcessID;
        PInvoke.CloseHandle(shot);
        return found;
    }
}
