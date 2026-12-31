using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;
using System.Text.Json;

namespace ComputerUse.Media;

/// <summary>libdatachannel の C の API（rtc.h）のうち、使うもの。版を上げるときは、Config と Packetizer の並びを rtc.h と比べる。</summary>
static unsafe partial class Rtc
{
    const string Library = "datachannel";

    [StructLayout(LayoutKind.Sequential)]
    public struct Config
    {
        public byte** IceServers; public int IceServersCount; public byte* Proxy, Bind; public int Certificate; public byte* CertificateFile, KeyFile, KeyPass; public int Policy;
        public byte IceTcp, IceMux, Manual, ForceMedia; public ushort PortBegin, PortEnd; public int Mtu, MaxMessage; public byte NoFingerprint;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct Packetizer
    {
        public uint Ssrc; public byte* Cname; public byte Type; public uint Clock; public ushort Sequence; public uint Timestamp; public ushort MaxFragment; public int Separator, Obu;
        public byte PlayoutId; public ushort PlayoutMin, PlayoutMax; public byte ColorId, ChromaH, ChromaV, Range, Primaries, Transfer, Matrix;
    }

    [LibraryImport(Library)] public static partial int rtcCreatePeerConnection(Config* config);
    [LibraryImport(Library)] public static partial int rtcClosePeerConnection(int peer);
    [LibraryImport(Library)] public static partial int rtcDeletePeerConnection(int peer);
    [LibraryImport(Library)] public static partial int rtcSetStateChangeCallback(int peer, delegate* unmanaged[Cdecl]<int, int, void*, void> callback);
    [LibraryImport(Library)] public static partial int rtcSetGatheringStateChangeCallback(int peer, delegate* unmanaged[Cdecl]<int, int, void*, void> callback);
    [LibraryImport(Library, StringMarshalling = StringMarshalling.Utf8)] public static partial int rtcSetLocalDescription(int peer, string type);
    [LibraryImport(Library, StringMarshalling = StringMarshalling.Utf8)] public static partial int rtcSetRemoteDescription(int peer, string sdp, string type);
    [LibraryImport(Library)] public static partial int rtcGetLocalDescription(int peer, byte* buffer, int size);
    [LibraryImport(Library, StringMarshalling = StringMarshalling.Utf8)] public static partial int rtcAddTrack(int peer, string sdp);
    [LibraryImport(Library)] public static partial int rtcDeleteTrack(int track);
    [LibraryImport(Library)] public static partial int rtcSetOpenCallback(int track, delegate* unmanaged[Cdecl]<int, void*, void> callback);
    [LibraryImport(Library)] public static partial int rtcSetMessageCallback(int track, delegate* unmanaged[Cdecl]<int, byte*, int, void*, void> callback);
    [LibraryImport(Library)] public static partial int rtcSendMessage(int track, byte* data, int size);
    [LibraryImport(Library)] public static partial int rtcSetH264Packetizer(int track, Packetizer* init);
    [LibraryImport(Library)] public static partial int rtcSetOpusPacketizer(int track, Packetizer* init);
    [LibraryImport(Library)] public static partial int rtcChainRtcpSrReporter(int track);
    [LibraryImport(Library)] public static partial int rtcChainRtcpNackResponder(int track, uint stored);
    [LibraryImport(Library)] public static partial int rtcSetTrackRtpTimestamp(int track, uint timestamp);
    [LibraryImport(Library)] public static partial void rtcCleanup();

    public static int Must(int result, [CallerArgumentExpression(nameof(result))] string? what = null) => result >= 0 ? result : throw new InvalidOperationException($"{what} = {result}");

    /// <summary>環境に入っている版（sagisysctl/shared/env.py が env/ に置く）を読み込む。使えなければ、直し方が分かる文の例外にする。</summary>
    public static void Load()
    {
        var env = Path.GetFullPath("../..", AppContext.BaseDirectory);
        using var installed = JsonDocument.Parse(File.ReadAllBytes(Path.Combine(env, "installed.json")));
        if (!installed.RootElement.TryGetProperty("libdatachannel", out var entry))
            throw new DllNotFoundException("libdatachannel がありません。sagisysctl computer_use build を実行してください");
        nint found;
        try
        {
            found = NativeLibrary.Load(Path.Combine(env, "libdatachannel", entry.GetProperty("version").GetString()!, "bin", "datachannel.dll"));
        }
        catch (Exception error) when (error is DllNotFoundException or BadImageFormatException)
        {
            throw new DllNotFoundException($"libdatachannel を読み込めません（{error.Message}）。Microsoft Visual C++ 再頒布可能パッケージ（x64）の有無を確認し、なければインストールしてから sagisysctl computer_use build を実行してください", error);
        }
        NativeLibrary.SetDllImportResolver(typeof(Rtc).Assembly, (name, _, _) => name == Library ? found : 0);
    }
}