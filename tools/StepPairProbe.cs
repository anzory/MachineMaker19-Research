// Research-only x64 worker for the pinned Pair and nested Twin STEP controls.
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

internal static class StepPairProbe
{
    internal const string PairDigest = "ba441a7c8096fdaf5e0a82a1860688ba11be547af091eb50131e10b2ef5db2e0";
    private const string TwinCD = "8bae99c6ddae43a9904cf45b4a56e4a44ee44e2850f580bfe159c07ef1dff4fa";
    private const string TwinDC = "4c2e763240e47b81ec93aa621cd5a10544b3a0da5eac1bced3114508ffd57a54";
    private static string Digest(byte[] bytes) => Convert.ToHexStringLower(SHA256.HashData(bytes));

    internal static bool IsTwin(string digest) => digest is TwinCD or TwinDC;
    internal static (int Models, int Nodes) Shape(string version, bool twin) => (version, twin) switch
    {
        ("19", false) => (2, 4),
        ("20", false) => (2, 6),
        ("19", true) => (4, 10),
        ("20", true) => (4, 14),
        _ => throw new InvalidDataException("Unknown build")
    };

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate void Start(int tolerance);
    [UnmanagedFunctionPointer(CallingConvention.StdCall, CharSet = CharSet.Unicode)]
    private delegate int Load([MarshalAs(UnmanagedType.LPWStr)] string path);
    [UnmanagedFunctionPointer(CallingConvention.StdCall, CharSet = CharSet.Unicode)]
    private delegate int Export([MarshalAs(UnmanagedType.LPWStr)] string directory,
        [MarshalAs(UnmanagedType.LPWStr)] string id, byte simplified);
    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    private delegate void Stop();

    private static void ConvertPair(string version, string input, string output)
    {
        string pin = version switch
        {
            "19" => "e08f4e42c557abc2c617a7528f4bf90f1253f0b0491643ff55a94725a7750464",
            "20" => "6900fe005708f90c386913ada85b12996ca0535198179a02aa8deb219fe21a00",
            _ => throw new InvalidDataException("Unknown build")
        };
        string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "Sprut Technology", "SprutCAM", "Version " + version, "MachineMaker");
        string bin = Path.Combine(root, "OSDMaker", "bin");
        string dll = Path.Combine(bin, "OSDMaker.dll");
        using var locked = File.OpenRead(dll);
        if (Convert.ToHexStringLower(SHA256.HashData(locked)) != pin)
            throw new InvalidDataException("Unreviewed converter");
        Environment.SetEnvironmentVariable("PATH", bin + Path.PathSeparator + Environment.SystemDirectory);
        nint module = NativeLibrary.Load(dll, typeof(StepPairProbe).Assembly,
            DllImportSearchPath.UseDllDirectoryForDependencies | DllImportSearchPath.System32);
        T Bind<T>(string name) where T : Delegate =>
            Marshal.GetDelegateForFunctionPointer<T>(NativeLibrary.GetExport(module, name));
        try
        {
            var start = Bind<Start>("Initialize");
            var load = Bind<Load>("Load");
            var export = Bind<Export>("ConvertToExplorer");
            var stop = Bind<Stop>("Finalize");
            start(0);
            try
            {
                if (load(input) == 0) throw new InvalidDataException("Load failed");
                if (export(output, "", 0) == 0) throw new InvalidDataException("Export failed");
            }
            finally { stop(); }
        }
        finally { NativeLibrary.Free(module); }
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct FileStandardInfo
    {
        public long AllocationSize, EndOfFile;
        public uint NumberOfLinks;
        public byte DeletePending, Directory;
    }

    [DllImport("kernel32.dll")]
    private static extern bool GetFileInformationByHandleEx(Microsoft.Win32.SafeHandles.SafeFileHandle file,
        int infoClass, out FileStandardInfo info, int size);

    internal static byte[] Read(FileInfo file)
    {
        if (file.Attributes.HasFlag(FileAttributes.ReparsePoint) || file.Length is < 0 or > 4194304)
            throw new InvalidDataException("Unexpected file");
        using var stream = file.OpenRead();
        if (!GetFileInformationByHandleEx(stream.SafeFileHandle, 1, out var info, Marshal.SizeOf<FileStandardInfo>()) ||
            info.NumberOfLinks != 1 || info.Directory != 0 || info.EndOfFile != file.Length ||
            File.GetAttributes(stream.SafeFileHandle).HasFlag(FileAttributes.ReparsePoint))
            throw new InvalidDataException("Unsafe file");
        byte[] bytes = new byte[checked((int)file.Length)];
        stream.ReadExactly(bytes);
        if (stream.ReadByte() != -1) throw new InvalidDataException("Changed file");
        return bytes;
    }

    private static void CollectErrors(FileInfo log, List<object> diagnostics)
    {
        var data = Read(log);
        string text;
        try { text = new UTF8Encoding(false, true).GetString(data); }
        catch (DecoderFallbackException)
        {
            text = CodePagesEncodingProvider.Instance.GetEncoding(1251)!.GetString(data);
        }
        if (text.StartsWith('\uFEFF')) text = text[1..];
        int line = 1;
        // Match Python splitlines(), including CRLF as a single line ending.
        for (int i = 0; i < text.Length; line++)
        {
            if (text.AsSpan(i).StartsWith("ERR:", StringComparison.Ordinal))
            {
                if (diagnostics.Count >= 65536) throw new InvalidDataException("Too many diagnostics");
                diagnostics.Add(new { code = "converter_error", line });
            }
            int end = text.AsSpan(i).IndexOfAny("\n\r\v\f\u001c\u001d\u001e\u0085\u2028\u2029");
            if (end < 0) break;
            i += end + 1;
            if (text[i-1] == '\r' && i < text.Length && text[i] == '\n') i++;
        }
    }

    internal static byte[] BuildManifest(string folder, string output, int modelCount, int nodeCount)
    {
        var models = new Dictionary<string, FileInfo>(StringComparer.Ordinal);
        var ordered = new List<FileInfo>();
        var messages = new List<FileInfo>();
        var diagnostics = new List<object>();
        var logs = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
        {
            "(LogSTEP).txt", "LogSTEP.txt", "pair.step(LogSTEP).txt", "pair(LogSTEP).txt",
            "pair.step (LogSTEP).txt", "pair (LogSTEP).txt"
        };
        FileInfo? tree = null;
        foreach (var dir in new[] { folder, output })
        {
            var directory = new DirectoryInfo(dir);
            if (directory.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException("Link");
            foreach (var item in directory.EnumerateFileSystemInfos())
            {
                if (item.Attributes.HasFlag(FileAttributes.ReparsePoint)) throw new InvalidDataException("Link");
                if (dir == folder && item is DirectoryInfo && item.FullName == output) continue;
                if (item is not FileInfo f) throw new InvalidDataException("Unexpected directory");
                if (dir == folder && f.Name == "pair.step") continue;
                if (logs.Contains(f.Name)) messages.Add(f);
                else if (dir == output && f.Name == "pair.step.JSON") tree = f;
                else if (dir == output && models.Count < modelCount && Regex.IsMatch(f.Name, @"\A[0-9a-f]{32}\.OSD\z"))
                    models.Add(f.Name, f);
                else throw new InvalidDataException("Unexpected converter output");
            }
        }
        if (tree is null || models.Count != modelCount) throw new InvalidDataException("Incomplete pair");
        var source = new UTF8Encoding(false, true).GetString(Read(tree));
        using var json = JsonDocument.Parse(source.StartsWith('\uFEFF') ? source[1..] : source,
            new JsonDocumentOptions { MaxDepth = 16, AllowDuplicateProperties = false });
        var nodes = new List<object>();
        void Visit(JsonElement entry, string id, string? parent)
        {
            if (nodes.Count >= nodeCount || entry.ValueKind != JsonValueKind.Object ||
                entry.EnumerateObject().Any(p => p.Name is not ("Name" or "Model" or "Items")))
                throw new InvalidDataException("Unexpected tree");
            string? name = entry.GetProperty("Name").GetString();
            string? model = entry.GetProperty("Model").GetString();
            if (string.IsNullOrEmpty(model)) model = null;
            else
            {
                // Use the enumerated files only. A raw Model value is never a path to open.
                if (!models.Remove(model, out var image)) throw new InvalidDataException("Unmatched OSD");
                ordered.Add(image);
            }
            nodes.Add(new { id, parent, name, model });
            var children = entry.GetProperty("Items");
            if (children.ValueKind == JsonValueKind.String && children.GetString() == "") return;
            int index = 0;
            foreach (var child in children.EnumerateArray()) Visit(child, $"{id}/Items/{index++}", id);
        }
        Visit(json.RootElement, "", null);
        if (models.Count != 0 || nodes.Count != nodeCount) throw new InvalidDataException("Unexpected pair shape");
        foreach (var log in messages.OrderBy(f => f.DirectoryName == folder ? 0 : 1)
                     .ThenBy(f => f.Name, StringComparer.OrdinalIgnoreCase))
            CollectErrors(log, diagnostics);
        var assets = ordered.Select(f => new { path = f.Name, sha256 = Digest(Read(f)), ch = "not_requested" }).ToArray();
        var bytes = JsonSerializer.SerializeToUtf8Bytes(
            new { schema = "mm.assembly/1", units = "unknown", nodes, models = assets, diagnostics });
        if (bytes.Length > 4194304) throw new InvalidDataException("Manifest too large");
        return bytes;
    }

    private static void Manifest(string folder, string output, int modelCount, int nodeCount)
    {
        var bytes = BuildManifest(folder, output, modelCount, nodeCount);
        using var file = new FileStream(Path.Combine(output, "pair.mm.json"), FileMode.CreateNew, FileAccess.Write);
        file.Write(bytes);
    }

    internal static int Main(string[] args)
    {
        if (!OperatingSystem.IsWindows() || RuntimeInformation.ProcessArchitecture != Architecture.X64 ||
            args is not ([_] or [_, "twin"])) return 2;
        try
        {
            string folder = Environment.CurrentDirectory;
            string input = Path.Combine(folder, "pair.step");
            bool twin = args.Length == 2;
            var source = new FileInfo(input);
            if (source.Length != (twin ? 4998 : 3757) ||
                (twin ? !IsTwin(Digest(Read(source))) : Digest(Read(source)) != PairDigest))
                throw new InvalidDataException("Expected private pair fixture");
#if PAIR_TEST
            // Only compiled by the temporary controls project. Never load a converter in replay mode.
            if (args is ["replay19" or "replay20"])
            {
                Manifest(folder, Path.Combine(folder, "export"), 2, args[0] == "replay19" ? 4 : 6);
                return 0;
            }
#endif
            if (args[0] is not ("19" or "20")) return 2;
            if (Directory.EnumerateFileSystemEntries(folder).Count() != 1)
                throw new InvalidDataException("Expected private pair fixture");
            string output = Directory.CreateDirectory(Path.Combine(folder, "export")).FullName;
            ConvertPair(args[0], input, output);
            var shape = Shape(args[0], twin);
            Manifest(folder, output, shape.Models, shape.Nodes);
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine($"{e.GetType().Name}: {e.Message}");
            return 1;
        }
    }
}
