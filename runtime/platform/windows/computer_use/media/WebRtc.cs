using Concentus;
using Windows.Win32;

namespace ComputerUse.Media;

/// <summary>libdatachannel での WebRTC。</summary>
sealed class WebRtc : IWebRtc
{
    /// <summary>部品が使えなければ例外</summary>
    public WebRtc()
    {
        Rtc.Load();
        OpusCodecFactory.AttemptToUseNativeLibrary = false;  // 本人の PATH にある opus.dll を読み込ませない。
        PInvoke.MFStartup(PInvoke.MF_VERSION, PInvoke.MFSTARTUP_FULL).ThrowOnFailure();
    }

    public ITab Receive(Action changed) => new Inlet(changed);
    public IOutlet Send(Action changed) => new Outlet(changed);

    public void Dispose()
    {
        Peer.Finish();
        PInvoke.MFShutdown();
    }
}