using System.Diagnostics;
using System.Globalization;
using System.Reflection.PortableExecutable;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Xml.Linq;
using Microsoft.Win32;
using Windows.ApplicationModel;
using Windows.Management.Deployment;
using Windows.Win32;
using Windows.Win32.Storage.FileSystem;
using Windows.Win32.System.Com;
using Windows.Win32.UI.Shell;

namespace ComputerUse;

/// <summary>
/// 起動できるアプリ 1 つ。File は実行ファイルの本当の場所で、ストアアプリで分からなければ空。Arguments と Folder は、ショートカットが決めた引数と作業フォルダー。
/// App は許可の単位で、同じ実行ファイルを違う引数で始めるものは、1 つの許可を分け合う。
/// </summary>
sealed record Installed(App App, string Name, string File, string Arguments, string Folder, string? Publisher, string? Version, Func<byte[]?> Icon)
{
    /// <summary>許可の単位が同じで、場所の違うものがほかにもある。同じ製品の別の版など。</summary>
    public bool Twin { get; init; }

    /// <summary>API の app_id。引数か、場所の違う同じ製品があれば、許可の単位の後ろに印を付けて見分ける。</summary>
    public string Id => Arguments == "" && !Twin ? App.Id : $"{App.Id}#{Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(Twin ? $"{Arguments}\n{File.ToLowerInvariant()}" : Arguments)))[..8]}";

    public bool Store => App.Package is not null;

    /// <summary>mark（Catalog.Live の 1 つ）が、このアプリか。</summary>
    public bool Is(string mark) => mark.Equals(Store ? App.Key : File, StringComparison.OrdinalIgnoreCase) || !Store && Starts(mark);

    /// <summary>
    /// このアプリの File が起動役で、path が、そこから始まって動き続ける本体か。下のフォルダーにある、同じ発行元のものを本体とみなす。
    /// 同じフォルダーのものは含めない。Office のように、別々のアプリや常駐するものが並ぶことがある。
    /// </summary>
    bool Starts(string path)
    {
        var home = Path.GetDirectoryName(File)!;
        if (App.Signer is null || !Apps.Under(path, home) || home.Equals(Path.GetDirectoryName(path), StringComparison.OrdinalIgnoreCase))
            return false;
        try
        {
            return Apps.Helps(Apps.At(path), path, App, File);
        }
        catch (Refused)
        {
            return false;  // 終わって、消えた。
        }
    }

    /// <summary>アプリが決めた、いつも開けない理由。なければ null。</summary>
    public string? Barred => App.Closed ? "closed" : !Store && Catalog.Elevates(File) ? "elevation" : null;

    /// <summary>空白で区切った語を、どれも含むか。大文字と小文字、全角と半角、ひらがなとカタカナは区別しない。</summary>
    public bool Fits(string query) => query.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries).All(word => new[] { Name, App.Name, Path.GetFileName(File), Publisher, App.Package }.Any(text =>
        text is not null && CultureInfo.CurrentCulture.CompareInfo.IndexOf(text, word, CompareOptions.IgnoreCase | CompareOptions.IgnoreWidth | CompareOptions.IgnoreKanaType) >= 0));
}

/// <summary>この PC でユーザーが使えるアプリを調べる。ストアアプリ、スタートメニューのショートカット、インストールの記録の順に見て、同じアプリは 1 つにまとめる。覚えておかず、頼まれるたびに調べ直す。</summary>
static partial class Catalog
{
    /// <summary>まだ署名などを調べていない候補。</summary>
    sealed record Found(string Name, string File, string Arguments, string Folder, (string File, int Index) Icon);

    static readonly Lock one = new();
    static Task<List<Installed>>? making;

    /// <summary>名前の順。due までに調べ終わらなければ断る。調べるのは続けるので、次は早く済む。</summary>
    public static List<Installed> List(long due)
    {
        Task<List<Installed>> task;
        lock (one)
            task = making = making is { IsCompleted: false } ? making : Shell.Run(Make);
        return task.Wait((int)Math.Max(0, due - Environment.TickCount64)) ? task.Result : throw new Refused("late");
    }

    static List<Installed> Make()
    {
        var shortcuts = Shortcuts().DistinctBy(each => (each.File.ToLowerInvariant(), each.Arguments)).ToList();
        var all = shortcuts.Concat(Recorded(shortcuts));
        var apps = all.AsParallel().AsOrdered().Select(Examine).OfType<Installed>().ToList();  // 署名のないものは、中身の全部を読む。
        var twins = apps.GroupBy(each => each.App.Id).SelectMany(each => each.Select(one => one with { Twin = each.Any(other => !other.File.Equals(one.File, StringComparison.OrdinalIgnoreCase)) }));
        return [.. Tell(Packaged().Concat(twins).DistinctBy(each => each.Id)).OrderBy(each => each.Name, StringComparer.CurrentCultureIgnoreCase).ThenBy(each => each.Id, StringComparer.Ordinal)];
    }

    /// <summary>名前の同じものがあれば、名前の後に、違いの分かる引数か場所を添える。</summary>
    static IEnumerable<Installed> Tell(IEnumerable<Installed> all) => all.GroupBy(each => each.Name, StringComparer.CurrentCultureIgnoreCase).SelectMany(each => each.Select(one =>
    {
        const int Most = 100;  // 添える文字数
        if (one.Store || each.Count() == 1)
            return one;
        var mark = each.Any(other => other != one && other.File.Equals(one.File, StringComparison.OrdinalIgnoreCase)) ? one.Arguments : one.File;
        return mark == "" ? one : one with { Name = $"{one.Name}（{(mark.Length > Most ? mark[..Most] + "…" : mark)}）" };
    }));

    static Installed? Examine(Found found)
    {
        try
        {
            var app = Apps.At(found.File, found.Arguments);
            var about = FileVersionInfo.GetVersionInfo(found.File);
            return new(app, found.Name, found.File, found.Arguments, found.Folder, app.Publisher ?? Text(about.CompanyName), Text(about.ProductVersion) ?? Text(about.FileVersion), () => Icons.At(found.Icon.File, found.Icon.Index) ?? Icons.At(found.File));
        }
        catch (Exception error) when (error is Refused or IOException or UnauthorizedAccessException)
        {
            return null;  // 消えたか、読めない。
        }
    }

    static string? Text(string? text) => text?.Trim() is { Length: > 0 } found ? found : null;

    // --- ストアアプリ ---

    static List<Installed> Packaged()
    {
        var found = new List<Installed>();
        foreach (var package in new PackageManager().FindPackagesForUserWithPackageTypes("", PackageTypes.Main))
            try
            {
                if (package.GetAppListEntries() is not { Count: > 0 } entries)
                    continue;
                var programs = Programs(package);
                var version = package.Id.Version;
                foreach (var entry in entries)
                {
                    var (id, name, file) = (entry.AppUserModelId, entry.DisplayInfo.DisplayName, programs.GetValueOrDefault(entry.AppUserModelId.Split('!')[^1]));
                    // 何が動くか分からなければ、端末などかもしれないので、開かない。
                    var app = new App(Apps.StoreKey(id), name, Texts.Store(id), Closed: file is null || Apps.Barred(file)) { Package = package.Id.FamilyName };
                    found.Add(new(app, name, file ?? "", "", "", Text(package.PublisherDisplayName), $"{version.Major}.{version.Minor}.{version.Build}.{version.Revision}", () => Logo(() => entry.DisplayInfo)));
                }
            }
            catch (Exception) { }  // 壊れたパッケージや、更新の途中のもの。番号ごとに違う例外になる。1 つのために、一覧を断らない。
        return found;
    }

    /// <summary>パッケージの中のアプリの番号と、その実行ファイル。</summary>
    static Dictionary<string, string> Programs(Package package)
    {
        var found = new Dictionary<string, string>();
        foreach (var each in XDocument.Load(Path.Combine(package.InstalledPath, "AppxManifest.xml")).Descendants().Where(each => each.Name.LocalName == "Application"))
            if (each.Attribute("Id")?.Value is { } id && each.Attribute("Executable")?.Value is { } program
                && (Path.Combine(package.InstalledPath, program) is var inside && File.Exists(inside) ? inside : Outside(package, program)) is { } file)
                found[id] = file;
        return found;
    }

    /// <summary>パッケージの外に置かれた実行ファイル。なければ null。</summary>
    static string? Outside(Package package, string program)
    {
        try
        {
            return package.EffectiveExternalPath is { Length: > 0 } folder && Path.Combine(folder, program) is var file && File.Exists(file) ? file : null;
        }
        catch (Exception)  // 外の場所を持たない。番号ごとに違う例外になる。
        {
            return null;
        }
    }

    /// <summary>許可の単位の Key が、入っているストアアプリなら、その絵。</summary>
    public static byte[]? Logo(string key) => key.StartsWith(Apps.StoreKey("")) ? Logo(() => AppInfo.GetFromAppUserModelId(key[Apps.StoreKey("").Length..]).DisplayInfo) : null;

    static byte[]? Logo(Func<AppDisplayInfo> about)
    {
        const int Large = 4 * Icons.Side;  // 余白を切り取っても、粗くならない大きさ
        try
        {
            using var stream = about().GetLogo(new(Large, Large)).OpenReadAsync().AsTask().GetAwaiter().GetResult().AsStreamForRead();
            using var picture = Image.FromStream(stream);
            return Icons.Png(picture, trim: true);
        }
        catch (Exception)  // 絵のないアプリや、読めない絵、もう入っていないアプリ。
        {
            return null;
        }
    }

    // --- スタートメニュー ---

    static IEnumerable<Found> Shortcuts()
    {
        static string Place(Environment.SpecialFolder folder) => Environment.GetFolderPath(folder);
        string[] startup = [Place(Environment.SpecialFolder.Startup), Place(Environment.SpecialFolder.CommonStartup)];  // サインインのときに始めるもので、ユーザーが選ぶアプリではない。
        foreach (var folder in new[] { Place(Environment.SpecialFolder.StartMenu), Place(Environment.SpecialFolder.CommonStartMenu) }.Where(Directory.Exists))
            foreach (var file in Directory.EnumerateFiles(folder, "*.lnk", new EnumerationOptions { RecurseSubdirectories = true }))
                if (!startup.Any(each => each != "" && Apps.Under(file, each)) && Read(file) is { } found)
                    yield return found;
    }

    /// <summary>ショートカットの中身。アプリの実行ファイルを指していなければ null。</summary>
    static unsafe Found? Read(string file)
    {
        try
        {
            var link = (IShellLinkW)new ShellLink();
            ((IPersistFile)link).Load(file, STGM.STGM_READ);
            const int Size = 8192;
            var text = stackalloc char[Size];
            WIN32_FIND_DATAW about;
            link.GetPath(text, Size, &about, 0);
            if (Program(Advertised(file) ?? new(text)) is not { } program)
                return null;
            link.GetArguments(text, Size);
            var arguments = new string(text).Trim();
            link.GetWorkingDirectory(text, Size);
            var folder = Expand(new(text));
            link.GetIconLocation(text, Size, out var index);
            return new(Title(file), program, arguments, folder, Expand(new(text)) is { Length: > 0 } picture ? (picture, index) : (program, 0));
        }
        catch (Exception error) when (error is COMException or IOException or UnauthorizedAccessException or ArgumentException)
        {
            return null;
        }
    }

    static string Until(ReadOnlySpan<char> text) => text.IndexOf('\0') is >= 0 and var end ? new(text[..end]) : new(text);

    static string Expand(string path) => Environment.ExpandEnvironmentVariables(path);

    /// <summary>Windows インストーラーが作る、実行ファイルの場所の代わりに部品の番号を持つショートカットの、実行ファイル。普通のショートカットなら null。</summary>
    static string? Advertised(string file)
    {
        Span<char> product = stackalloc char[39], feature = stackalloc char[39], component = stackalloc char[39], path = stackalloc char[1024];
        if (PInvoke.MsiGetShortcutTarget(file, product, feature, component) != 0)
            return null;
        var size = (uint)path.Length;
        return PInvoke.MsiGetComponentPath(Until(product), Until(component), path, ref size) == Windows.Win32.System.ApplicationInstallationAndServicing.INSTALLSTATE.INSTALLSTATE_LOCAL ? Until(path) : "";
    }

    /// <summary>アプリの実行ファイルなら、その本当の場所。説明の文書や Web ページ、アンインストーラーなら null。</summary>
    static string? Program(string path)
    {
        path = Expand(path);
        if (!path.EndsWith(".exe", StringComparison.OrdinalIgnoreCase) || Removers().IsMatch(Path.GetFileName(path)))
            return null;
        try
        {
            return Apps.Real(path);
        }
        catch (Refused)
        {
            return null;  // アプリは消えて、ショートカットだけが残っている。
        }
    }

    [GeneratedRegex(@"^(unins|uninst|msiexec\.)", RegexOptions.IgnoreCase)]
    private static partial Regex Removers();

    /// <summary>スタートメニューに出る名前。Windows に付属のものは、言語ごとに違う。</summary>
    static unsafe string Title(string file)
    {
        var kind = typeof(IShellItem).GUID;
        object item;
        fixed (char* path = file)
            PInvoke.SHCreateItemFromParsingName(path, null, &kind, out item).ThrowOnFailure();
        ((IShellItem)item).GetDisplayName(SIGDN.SIGDN_NORMALDISPLAY, out var found);
        var name = found.ToString();
        Marshal.FreeCoTaskMem((nint)found.Value);
        return name.EndsWith(".lnk", StringComparison.OrdinalIgnoreCase) ? name[..^4] : name;
    }

    // --- インストールの記録 ---

    /// <summary>スタートメニューに出ないアプリ。記録には実行ファイルの場所という項目がないので、アイコンの場所から決める。known と同じアプリのものは除く。</summary>
    static List<Found> Recorded(List<Found> known)
    {
        var found = new List<Found>();
        foreach (var (hive, view) in new[] { (RegistryHive.CurrentUser, RegistryView.Default), (RegistryHive.LocalMachine, RegistryView.Registry64), (RegistryHive.LocalMachine, RegistryView.Registry32) })
        {
            using var root = RegistryKey.OpenBaseKey(hive, view);
            using var all = root.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall");
            foreach (var name in all?.GetSubKeyNames() ?? [])
            {
                using var key = all!.OpenSubKey(name);
                string? Value(string item) => Text(key?.GetValue(item) as string);
                if (Value("DisplayName") is not { } title || key?.GetValue("SystemComponent") is 1 || Value("ParentKeyName") is not null
                    || Value("DisplayIcon") is not { } icon || Pictured().Match(icon) is not { Success: true } match || Program(match.Groups[1].Value) is not { } file)
                    continue;
                var home = Path.GetDirectoryName(file)!;
                if (Setups().IsMatch(file) || known.Concat(found).Any(each => each.Name == title || Apps.Under(each.File, home) || Apps.Under(file, Path.GetDirectoryName(each.File)!)))
                    continue;
                found.Add(new(title, file, "", "", (file, 0)));
            }
        }
        return found;
    }

    [GeneratedRegex("""^"?(.+?\.exe)"?\s*(,\s*-?\d+)?$""", RegexOptions.IgnoreCase)]
    private static partial Regex Pictured();

    /// <summary>入れ直しや削除のために残してあるもの。</summary>
    [GeneratedRegex(@"\\Package Cache\\|\\Windows\\Installer\\|(setup|install|redist)[^\\]*$", RegexOptions.IgnoreCase)]
    private static partial Regex Setups();

    // --- 実行ファイルの性質と、動いているもの ---

    /// <summary>端末の画面で動くものか。調べられなければ、そうみなす。</summary>
    public static bool Console(string path)
    {
        try
        {
            using var file = new PEReader(new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete));
            return file.PEHeaders.PEHeader?.Subsystem == Subsystem.WindowsCui;
        }
        catch (Exception error) when (error is BadImageFormatException or IOException or UnauthorizedAccessException)
        {
            return true;  // Windows の実行ファイルではないか、読めない。
        }
    }

    /// <summary>起動すると、管理者の権限への昇格を求めるものか。マニフェストがないか読めなければ、求めないとみなす。ほかの理由で昇格が要るときは、起動を Windows が断る。</summary>
    public static unsafe bool Elevates(string path)
    {
        using var file = PInvoke.LoadLibraryEx(path, Windows.Win32.System.LibraryLoader.LOAD_LIBRARY_FLAGS.LOAD_LIBRARY_AS_DATAFILE | Windows.Win32.System.LibraryLoader.LOAD_LIBRARY_FLAGS.LOAD_LIBRARY_AS_IMAGE_RESOURCE);
        const int Own = 1, Manifest = 24;  // CREATEPROCESS_MANIFEST_RESOURCE_ID、RT_MANIFEST
        var module = (Windows.Win32.Foundation.HMODULE)file.DangerousGetHandle();
        if (file.IsInvalid || PInvoke.FindResource(module, (char*)Own, (char*)Manifest) is not { IsNull: false } found)
            return false;
        var text = new ReadOnlySpan<byte>(PInvoke.LockResource(PInvoke.LoadResource(module, found)), (int)PInvoke.SizeofResource(module, found));
        return Asks(text.ToArray(), Apps.Elevatable);
    }

    /// <summary>マニフェストが昇格を求めるか。highestAvailable は、今より強い権限を使えるユーザー（elevatable）のときだけ。</summary>
    static bool Asks(byte[] manifest, bool elevatable)
    {
        try
        {
            using var text = new StreamReader(new MemoryStream(manifest), Encoding.UTF8);  // 文字の種類は、先頭の印で決まる。
            var level = XDocument.Parse(text.ReadToEnd().Trim('\0', ' ', '\t', '\r', '\n')).Descendants().FirstOrDefault(each => each.Name.LocalName == "requestedExecutionLevel")?.Attribute("level")?.Value.Trim();
            return "requireAdministrator".Equals(level, StringComparison.OrdinalIgnoreCase) || elevatable && "highestAvailable".Equals(level, StringComparison.OrdinalIgnoreCase);
        }
        catch (System.Xml.XmlException)
        {
            return false;
        }
    }

    /// <summary>その画面で動いているもの。実行ファイルの場所か、ストアアプリなら許可の単位の Key。Windows が止めて待たせているストアアプリは、画面がなく、頼みも受けないので数えない。</summary>
    public static HashSet<string> Live(uint session)
    {
        var found = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var each in Process.GetProcesses())
            using (each)
                if ((uint)each.SessionId == session)
                    if (Apps.StoreKey((uint)each.Id) is not { } key)
                        found.Add(Apps.Path((uint)each.Id) ?? "");
                    else if (!Waiting(each))
                        found.Add(key);
        return found;
    }

    static bool Waiting(Process process)
    {
        try
        {
            return process.Threads.Cast<ProcessThread>().All(each => each.ThreadState == System.Diagnostics.ThreadState.Wait && each.WaitReason == ThreadWaitReason.Suspended);
        }
        catch (InvalidOperationException)
        {
            return true;  // 終わった。
        }
    }
}

/// <summary>Windows のシェルの機能を使うスレッド。ほかのスレッドからは使えないか、止まるものがある。</summary>
static class Shell
{
    public static Task<T> Run<T>(Func<T> work)
    {
        var done = new TaskCompletionSource<T>(TaskCreationOptions.RunContinuationsAsynchronously);
        var thread = new Thread(() =>
        {
            try
            {
                done.SetResult(work());
            }
            catch (Exception error)
            {
                done.SetException(error);
            }
        }) { IsBackground = true };
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        return done.Task;
    }
}
