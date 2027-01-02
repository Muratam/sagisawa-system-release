using System.Collections.Concurrent;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Text.Json.Serialization;
using System.Text.RegularExpressions;
using Windows.Win32;
using Windows.Win32.Foundation;
using Windows.Win32.Security;
using Windows.Win32.Security.WinTrust;
using Windows.Win32.Storage.FileSystem;
using Windows.Win32.System.Threading;

namespace ComputerUse;

/// <summary>許可の単位。Key で見分け、Name と Origin（発行元か場所）はユーザーに見せる。Closed なら、許可を求めずに断る。</summary>
sealed record App(string Key, string Name, string Origin, bool Closed = false)
{
    /// <summary>ストアアプリならそのパッケージ、署名があればその名前。別の実行ファイルが同じアプリの部品かを見分けるのに使う。</summary>
    [JsonIgnore] public string? Package { get; init; }
    [JsonIgnore] public string? Signer { get; init; }
    /// <summary>署名で確かめた発行元の名前。</summary>
    [JsonIgnore] public string? Publisher { get; init; }

    /// <summary>API の app_id。</summary>
    [JsonIgnore] public string Id => IdOf(Key);

    /// <summary>署名のないアプリの Key が持つ、実行ファイルの場所。ほかは null。</summary>
    public static string? PathOf(string key) => key.StartsWith("file ") ? key[5..key.LastIndexOf(' ')] : null;

    /// <summary>Key の、API に出す形。版によらない。署名のないアプリは場所だけで作るので、更新しても変わらないが、許可は中身のハッシュまで含む Key で見分ける。</summary>
    public static string IdOf(string key)
    {
        if (key == "")
            return "";  // 見分けられないアプリ
        var (kind, rest) = (key[..key.IndexOf(' ')], key[(key.IndexOf(' ') + 1)..]);
        return kind == "store" ? $"store:{rest}" : $"{kind}:{Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(kind == "file" ? rest[..rest.LastIndexOf(' ')] : rest)))[..16]}";
    }
}

/// <summary>
/// 窓のアプリを、窓の題名やファイル名のように簡単に偽れる情報を使わずに見分ける。
/// ストアアプリは Windows が管理する識別子、署名のあるものは発行元と署名に守られた製品の情報、ほかは場所と中身のハッシュを使う。
/// 署名のあるアプリは更新しても同じ、署名のないアプリは更新すると別のアプリになる。
/// </summary>
static partial class Apps
{
    /// <summary>見分けられないアプリ。</summary>
    public static readonly App Unknown = new("", Texts.UnknownApp, "", Closed: true);
    // 扱わせないアプリ。Chrome はサイトごとの許可がある拡張機能で扱う。端末と資格情報の画面では、ユーザーとして何でもできてしまう。
    // 端末かどうかは、実行ファイルの性質からは分からない（仮想の端末を使う部品は、開発用のエディターなども持つ）。そこで、窓を持つプログラムの名前を並べる。並べていない端末は、ユーザーが許可しないことで防ぐ。
    static readonly HashSet<string> ClosedFiles = new(StringComparer.OrdinalIgnoreCase)
    {
        "chrome.exe", "chrome_proxy.exe", "CredentialUIBroker.exe", "consent.exe",
        "WindowsTerminal.exe", "OpenConsole.exe", "conhost.exe", "powershell_ise.exe",
        "mintty.exe", "git-bash.exe", "git-cmd.exe",  // Git Bash・MSYS2・Cygwin
        "wslg.exe", "msrdc.exe",  // Linux の画面のアプリ。窓はどれも msrdc.exe が持ち、中が端末かは分からない。
        "alacritty.exe", "wezterm-gui.exe", "rio.exe", "warp.exe", "Tabby.exe", "Hyper.exe", "FluentTerminal.App.exe", "ConEmu.exe", "ConEmu64.exe", "Cmder.exe",
        "putty.exe", "kitty.exe", "kitty_portable.exe", "ttermpro.exe", "MobaXterm.exe",  // 別の PC の端末
        "Rgui.exe",  // 書いたプログラムをその場で動かす画面。Python の IDLE は Closes で見分ける。
    };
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
        return process == Environment.ProcessId || path == Environment.ProcessPath || Forbidden(path, () => CommandLine(opened)) ? app with { Closed = true } : app;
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

    /// <summary>起動する前の実行ファイル。path は Real で調べた場所、arguments は起動するときの引数。</summary>
    public static App At(string path, string arguments = "")
    {
        try
        {
            if (!path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) || !File.Exists(path))
                throw new Refused("path");
            var app = files.GetOrAdd((path, File.GetLastWriteTimeUtc(path)), _ => File_(path));
            return Barred(path, arguments) ? app with { Closed = true } : app;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            throw new Refused("path");
        }
    }

    /// <summary>起動を断る実行ファイルか。扱わせないアプリのほか、端末の画面で動くものも含む。開いた窓を扱わせないので、起動しても使えない。</summary>
    public static bool Barred(string path, string arguments = "") => path == Environment.ProcessPath || Forbidden(path, () => arguments) || Catalog.Console(path);

    /// <summary>プロセスの実行ファイル。調べられなければ null。</summary>
    public static string? Path(uint process)
    {
        using var opened = PInvoke.OpenProcess_SafeHandle(PROCESS_ACCESS_RIGHTS.PROCESS_QUERY_LIMITED_INFORMATION, false, process);
        return opened.IsInvalid ? null : Path(opened);
    }

    /// <summary>ストアアプリのプロセスなら、許可の単位の Key。ほかは null。</summary>
    public static string? StoreKey(uint process)
    {
        using var opened = PInvoke.OpenProcess_SafeHandle(PROCESS_ACCESS_RIGHTS.PROCESS_QUERY_LIMITED_INFORMATION, false, process);
        return !opened.IsInvalid && StoreId(opened) is { } id ? StoreKey(id) : null;
    }

    public static string StoreKey(string id) => $"store {id}";

    /// <summary>ファイルの名前を変えても、製品の情報に残る元の名前で見分ける。line は、起動したときの引数で、調べられなければ null。</summary>
    static bool Forbidden(string path, Func<string?> line) =>
        new[] { System.IO.Path.GetFileName(path), FileVersionInfo.GetVersionInfo(path).OriginalFilename }.Any(name => name is not null && Closes(name, line));

    /// <summary>扱わせない実行ファイルの名前か。IDLE は、ストア版なら idle3.12.exe のような名前で、ほかは Python のアプリと実行ファイルが同じなので、引数で見分ける。</summary>
    static bool Closes(string name, Func<string?> line) =>
        ClosedFiles.Contains(name) || Idle().IsMatch(name) || Python().IsMatch(name) && (line() is not { } text || text.Contains("idlelib", StringComparison.OrdinalIgnoreCase));

    [GeneratedRegex(@"^idle[\d.]*\.exe$", RegexOptions.IgnoreCase)]
    private static partial Regex Idle();

    [GeneratedRegex(@"^py(thon)?w?[\d.]*\.exe$", RegexOptions.IgnoreCase)]
    private static partial Regex Python();

    /// <summary>プロセスを起動したときの、実行ファイルと引数の並び。調べられなければ null。</summary>
    static unsafe string? CommandLine(SafeHandle process)
    {
        const int Line = 60;  // ProcessCommandLineInformation
        var data = new byte[sizeof(UNICODE_STRING) + 65536];
        fixed (byte* start = data)
        {
            uint size = 0;
            if (Windows.Wdk.PInvoke.NtQueryInformationProcess((HANDLE)process.DangerousGetHandle(), (Windows.Wdk.System.Threading.PROCESSINFOCLASS)Line, start, (uint)data.Length, &size).SeverityCode != NTSTATUS.Severity.Success)
                return null;
            var text = (UNICODE_STRING*)start;
            return new string(text->Buffer.Value, 0, text->Length / sizeof(char));
        }
    }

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

    public static bool Under(string path, string folder) => path.StartsWith(folder.TrimEnd('\\') + '\\', StringComparison.OrdinalIgnoreCase);

    static string? StoreId(SafeHandle process)
    {
        Span<char> name = stackalloc char[256];
        var size = (uint)name.Length;
        return PInvoke.GetApplicationUserModelId(process, ref size, name) == WIN32_ERROR.ERROR_SUCCESS ? new string(name[..((int)size - 1)]) : null;
    }

    static App? Store(SafeHandle process, string path) => StoreId(process) is { } id ? new App(StoreKey(id), StoreName(id) ?? Title(path), Texts.Store(id)) { Package = id.Split('!')[0] } : null;

    /// <summary>スタートメニューに出る名前。実行ファイルの説明は、mspaint.exe のように、ユーザーの知る名前と違うことがある。</summary>
    static string? StoreName(string id)
    {
        try
        {
            return Windows.ApplicationModel.AppInfo.GetFromAppUserModelId(id).DisplayInfo.DisplayName is { Length: > 0 } name ? name : null;
        }
        catch (Exception)  // 更新の途中など。番号ごとに違う例外になる。
        {
            return null;
        }
    }

    static App File_(string path)
    {
        if (Signed(path))
        {
#pragma warning disable SYSLIB0057  // 署名から証明書を取り出す方法は、ほかにない。
            using var signer = X509CertificateLoader.LoadCertificate(X509Certificate.CreateFromSignedFile(path).GetRawCertData());
#pragma warning restore SYSLIB0057
            var product = FileVersionInfo.GetVersionInfo(path).OriginalFilename is { Length: > 0 } original ? original : System.IO.Path.GetFileName(path);
            var publisher = signer.GetNameInfo(X509NameType.SimpleName, false);
            return new App($"signed {signer.Subject} {product}", Title(path), Texts.Publisher(publisher, path)) { Signer = signer.Subject, Publisher = publisher };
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

    /// <summary>ユーザーが管理者で、この処理は、昇格を尋ねる前の弱い権限で動いているか。標準のユーザーか、昇格の確認を切ってあれば偽。</summary>
    public static bool Elevatable => elevatable.Value;

    static readonly Lazy<bool> elevatable = new(() =>
    {
        using var self = Process.GetCurrentProcess();
        if (!PInvoke.OpenProcessToken(self.SafeHandle, TOKEN_ACCESS_MASK.TOKEN_QUERY, out var token))
            return false;
        using (token)
            unsafe
            {
                TOKEN_ELEVATION_TYPE type;
                return PInvoke.GetTokenInformation(token, TOKEN_INFORMATION_CLASS.TokenElevationType, &type, sizeof(TOKEN_ELEVATION_TYPE), out _) && type == TOKEN_ELEVATION_TYPE.TokenElevationTypeLimited;
            }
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
