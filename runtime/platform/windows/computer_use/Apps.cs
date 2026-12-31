using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text.Json.Serialization;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Security;
using Windows.Win32.Security.WinTrust;
using Windows.Win32.Storage.FileSystem;
using Windows.Win32.System.Threading;

namespace ComputerUse;

/// <summary>許可の単位。Key で見分け、Name と Origin（発行元か場所）は本人に見せる。Closed なら、許可を求めずに断る。</summary>
sealed record App(string Key, string Name, string Origin, bool Closed = false)
{
    /// <summary>ストアアプリならそのパッケージ、署名があればその名前。別の実行ファイルが同じアプリの部品かを見分けるのに使う。</summary>
    [JsonIgnore] public string? Package { get; init; }
    [JsonIgnore] public string? Signer { get; init; }
}

/// <summary>
/// 窓のアプリを、窓の題名やファイル名のように簡単に偽れる情報を使わずに見分ける。
/// ストアアプリは Windows が管理する識別子、署名のあるものは発行元と署名に守られた製品の情報、ほかは場所と中身のハッシュを使う。
/// 署名のあるアプリは更新しても同じ、署名のないアプリは更新すると別のアプリになる。
/// </summary>
static class Apps
{
    /// <summary>見分けられないアプリ。</summary>
    public static readonly App Unknown = new("", Texts.UnknownApp, "", Closed: true);
    // 扱わせないアプリ。Chrome はサイトごとの許可がある拡張機能で扱う。端末と資格情報の画面では、本人として何でもできてしまう。
    static readonly HashSet<string> ClosedFiles = new(StringComparer.OrdinalIgnoreCase) { "chrome.exe", "WindowsTerminal.exe", "OpenConsole.exe", "conhost.exe", "CredentialUIBroker.exe", "consent.exe" };
    static readonly HashSet<string> ClosedClasses = ["ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS"];

    static readonly ConcurrentDictionary<(string Path, DateTime Written), App> files = [];

    /// <summary>process は、窓のプロセス。</summary>
    public static App Of(HWND window, uint process)
    {
        var app = Of(process);
        return ClosedClasses.Contains(Surface.Class(window)) ? app with { Closed = true } : app;
    }

    public static App Of(uint process)
    {
        using var opened = PInvoke.OpenProcess_SafeHandle(PROCESS_ACCESS_RIGHTS.PROCESS_QUERY_LIMITED_INFORMATION, false, process);
        if (opened.IsInvalid || Elevated(opened) || Path(opened) is not { } path)
            return Unknown;
        App app;
        try
        {
            app = Store(opened, path) ?? files.GetOrAdd((path, File.GetLastWriteTimeUtc(path)), _ => File_(path));
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            return Unknown;  // 更新などで、動いている間に実行ファイルがなくなった。
        }
        return process == Environment.ProcessId || path == Environment.ProcessPath || Forbidden(path) ? app with { Closed = true } : app;
    }

    /// <summary>ファイルの本当の場所。区切りの違い、「..」、短い名前、リンクをなくし、動いているプロセスの場所（Path）と比べられるようにする。path は絶対パス。</summary>
    public static string Real(string path)
    {
        if (!System.IO.Path.IsPathFullyQualified(path))
            throw new Refused("path");
        try
        {
            using var file = File.OpenHandle(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            Span<char> found = stackalloc char[32768];
            var size = (int)PInvoke.GetFinalPathNameByHandle(file, found, GETFINALPATHNAMEBYHANDLE_FLAGS.FILE_NAME_NORMALIZED);
            const string Long = @"\\?\", Share = @"\\?\UNC\";
            var real = size == 0 || size > found.Length ? throw new Refused("path") : new string(found[..size]);
            return real.StartsWith(Share) ? @"\\" + real[Share.Length..] : real.StartsWith(Long) ? real[Long.Length..] : real;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
        {
            throw new Refused("path");
        }
    }

    /// <summary>起動する前の実行ファイル。path は Real で調べた場所。</summary>
    public static App At(string path)
    {
        try
        {
            if (!path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) || !File.Exists(path))
                throw new Refused("path");
            var app = files.GetOrAdd((path, File.GetLastWriteTimeUtc(path)), _ => File_(path));
            return path == Environment.ProcessPath || Forbidden(path) ? app with { Closed = true } : app;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            throw new Refused("path");
        }
    }

    /// <summary>プロセスの実行ファイル。調べられなければ null。</summary>
    public static string? Path(uint process)
    {
        using var opened = PInvoke.OpenProcess_SafeHandle(PROCESS_ACCESS_RIGHTS.PROCESS_QUERY_LIMITED_INFORMATION, false, process);
        return opened.IsInvalid ? null : Path(opened);
    }

    /// <summary>この画面で、その実行ファイルが動いているか。path は Real で調べた場所。</summary>
    public static bool Running(string path)
    {
        foreach (var each in Process.GetProcesses())
            using (each)
                if ((uint)each.SessionId == Session.Own)
                    if (string.Equals(Path((uint)each.Id), path, StringComparison.OrdinalIgnoreCase))
                        return true;
        return false;
    }

    /// <summary>ファイルの名前を変えても、製品の情報に残る元の名前で見分ける。</summary>
    static bool Forbidden(string path) =>
        ClosedFiles.Contains(System.IO.Path.GetFileName(path)) || FileVersionInfo.GetVersionInfo(path).OriginalFilename is { } name && ClosedFiles.Contains(name);

    static unsafe string? Path(SafeHandle process)
    {
        Span<char> path = stackalloc char[32768];
        var size = (uint)path.Length;
        return PInvoke.QueryFullProcessImageName(process, PROCESS_NAME_FORMAT.PROCESS_NAME_WIN32, path, ref size) ? new string(path[..(int)size]) : null;
    }

    /// <summary>
    /// 別の実行ファイルが、同じアプリの部品か。path は、それぞれの実行ファイルの場所。
    /// 同じパッケージか、同じ発行元の署名があって、親のフォルダーの中にあるもの。フォルダーだけ、署名だけでは、並べて置いた別のアプリや、同じ会社の別のアプリを含んでしまう。
    /// Windows のフォルダーには別々のアプリが並ぶので、部品とみなさない。
    /// </summary>
    public static bool Helps(App child, string path, App parent, string home) =>
        child.Package is not null && child.Package == parent.Package
        || child.Signer is not null && child.Signer == parent.Signer && Under(path, System.IO.Path.GetDirectoryName(home)!) && !Under(path, Environment.GetFolderPath(Environment.SpecialFolder.Windows));

    static bool Under(string path, string folder) => path.StartsWith(folder.TrimEnd('\\') + '\\', StringComparison.OrdinalIgnoreCase);

    static App? Store(SafeHandle process, string path)
    {
        Span<char> name = stackalloc char[256];
        var size = (uint)name.Length;
        if (PInvoke.GetApplicationUserModelId(process, ref size, name) != WIN32_ERROR.ERROR_SUCCESS)
            return null;
        var id = new string(name[..((int)size - 1)]);
        return new App($"store {id}", Title(path), Texts.Store(id)) { Package = id.Split('!')[0] };
    }

    static App File_(string path)
    {
        if (Signed(path))
        {
#pragma warning disable SYSLIB0057  // 署名から証明書を取り出す方法は、ほかにない。
            using var signer = X509CertificateLoader.LoadCertificate(X509Certificate.CreateFromSignedFile(path).GetRawCertData());
#pragma warning restore SYSLIB0057
            var product = FileVersionInfo.GetVersionInfo(path).OriginalFilename is { Length: > 0 } original ? original : System.IO.Path.GetFileName(path);
            return new App($"signed {signer.Subject} {product}", Title(path), Texts.Publisher(signer.GetNameInfo(X509NameType.SimpleName, false), path)) { Signer = signer.Subject };
        }
        using var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
        return new App($"file {path.ToLowerInvariant()} {Convert.ToHexString(SHA256.HashData(file))}", Title(path), Texts.Unsigned(path));
    }

    static string Title(string path) => FileVersionInfo.GetVersionInfo(path).FileDescription?.Trim() is { Length: > 0 } title ? title : System.IO.Path.GetFileNameWithoutExtension(path);

    /// <summary>ファイルに付いた署名が正しく、中身が変わっていないか。失効はネットワークを待つので調べない。</summary>
    static unsafe bool Signed(string path)
    {
        fixed (char* name = path)
        {
            var file = new WINTRUST_FILE_INFO { cbStruct = (uint)sizeof(WINTRUST_FILE_INFO), pcwszFilePath = name };
            var data = new WINTRUST_DATA
            {
                cbStruct = (uint)sizeof(WINTRUST_DATA), dwUIChoice = WINTRUST_DATA_UICHOICE.WTD_UI_NONE, fdwRevocationChecks = WINTRUST_DATA_REVOCATION_CHECKS.WTD_REVOKE_NONE,
                dwUnionChoice = WINTRUST_DATA_UNION_CHOICE.WTD_CHOICE_FILE, dwStateAction = WINTRUST_DATA_STATE_ACTION.WTD_STATEACTION_IGNORE,
                dwProvFlags = WINTRUST_DATA_PROVIDER_FLAGS.WTD_CACHE_ONLY_URL_RETRIEVAL,
            };
            data.Anonymous.pFile = &file;
            var action = PInvoke.WINTRUST_ACTION_GENERIC_VERIFY_V2;
            return PInvoke.WinVerifyTrust((HWND)(nint)(-1), ref action, &data) == 0;
        }
    }

    /// <summary>この処理より強い権限で動いているプロセスか。調べられなければ、強いとみなす。</summary>
    public static bool Stronger(uint process)
    {
        using var opened = PInvoke.OpenProcess_SafeHandle(PROCESS_ACCESS_RIGHTS.PROCESS_QUERY_LIMITED_INFORMATION, false, process);
        return opened.IsInvalid || Elevated(opened);
    }

    /// <summary>この処理より強い権限で動いているか。調べられなければ、強いとみなす。</summary>
    static unsafe bool Elevated(SafeHandle process) => Level(process) is not { } level || level > Own.Value;

    static readonly Lazy<uint> Own = new(() =>
    {
        using var self = Process.GetCurrentProcess();
        return Level(self.SafeHandle) ?? 0;
    });

    static unsafe uint? Level(SafeHandle process)
    {
        if (!PInvoke.OpenProcessToken(process, TOKEN_ACCESS_MASK.TOKEN_QUERY, out var token))
            return null;
        using (token)
        {
            var data = stackalloc byte[256];
            if (!PInvoke.GetTokenInformation(token, TOKEN_INFORMATION_CLASS.TokenIntegrityLevel, data, 256, out _))
                return null;
            var sid = ((TOKEN_MANDATORY_LABEL*)data)->Label.Sid;
            return *PInvoke.GetSidSubAuthority(sid, (uint)(*PInvoke.GetSidSubAuthorityCount(sid) - 1));
        }
    }
}
