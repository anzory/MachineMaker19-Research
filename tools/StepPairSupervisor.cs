// Research-only supervisor for pinned Pair and Twin samples in a fresh temporary directory.
using System.Diagnostics;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

internal static class StepPairSupervisor
{
    private static string Digest(byte[] bytes) => Convert.ToHexStringLower(SHA256.HashData(bytes));

    private static byte[] Source(string path, string? expected = null)
    {
        if (expected != null && !Regex.IsMatch(expected, @"\A[0-9a-f]{64}\z"))
            throw new InvalidDataException("STEP_DIGEST_FORMAT");
        var file = new FileInfo(path);
        if (file.Length != 3757 && (expected == null || file.Length != 4998))
            throw new InvalidDataException("STEP_FIXTURE_REQUIRED");
        var data = StepPairProbe.Read(file);
        string actual = Digest(data);
        if (expected != null && expected != actual) throw new InvalidDataException("STEP_DIGEST_MISMATCH");
        if (data.Length == 3757 ? actual != StepPairProbe.PairDigest : !StepPairProbe.IsTwin(actual))
            throw new InvalidDataException("STEP_FIXTURE_REQUIRED");
        return data;
    }

    private static string Summary(string path, byte[] input, byte[] manifest)
    {
        using var document = JsonDocument.Parse(manifest);
        var root = document.RootElement;
        var result = JsonSerializer.Serialize(new
        {
            manifestPath = path, manifestSha256 = Digest(manifest), sourceSha256 = Digest(input),
            temporary = true, units = root.GetProperty("units").GetString(),
            nodeCount = root.GetProperty("nodes").GetArrayLength(),
            modelCount = root.GetProperty("models").GetArrayLength(),
            diagnosticCount = root.GetProperty("diagnostics").GetArrayLength(),
            geometryChecked = false
        });
        if (Encoding.UTF8.GetByteCount(result) + 2 > 4096) throw new InvalidDataException("STEP_RESULT_SIZE");
        return result;
    }

    private static async Task Execute(string job, string scratch, string version, string mode, CancellationToken token)
    {
        var host = Environment.ProcessPath!;
        if (!Path.GetFileName(host).Equals("dotnet.exe", StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Run with dotnet");
        var start = new ProcessStartInfo(host)
        {
            WorkingDirectory = job, UseShellExecute = false, CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden, RedirectStandardInput = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            ArgumentList = { typeof(StepPairSupervisor).Assembly.Location, "--child", version, mode }
        };
        foreach (var key in new[] { "TEMP", "TMP", "TMPDIR" }) start.Environment[key] = scratch;
        token.ThrowIfCancellationRequested();
        using var limit = CancellationTokenSource.CreateLinkedTokenSource(token);
        limit.CancelAfter(TimeSpan.FromSeconds(60));
        using var child = Process.Start(start) ?? throw new IOException("Start");
        try
        {
            child.StandardInput.Close();
#if PAIR_SUPERVISOR_TEST
            if (mode == "stall")
            {
                var line = await child.StandardOutput.ReadLineAsync(limit.Token).AsTask()
                    .WaitAsync(TimeSpan.FromSeconds(10), token);
                if (line != "Locked") throw new InvalidDataException("Missing lock signal");
                limit.CancelAfter(TimeSpan.FromSeconds(2));
            }
#endif
            var output = child.StandardOutput.BaseStream.CopyToAsync(Stream.Null, limit.Token);
            var errors = child.StandardError.BaseStream.CopyToAsync(Stream.Null, limit.Token);
            await child.WaitForExitAsync(limit.Token);
            await Task.WhenAll(output, errors);
            if (child.ExitCode != 0) throw new IOException("Child exit " + child.ExitCode);
        }
        catch (OperationCanceledException) when (limit.IsCancellationRequested && !token.IsCancellationRequested)
        {
            throw new TimeoutException("Child timeout");
        }
        finally
        {
            if (!child.HasExited)
            {
                try { child.Kill(); }
                catch (InvalidOperationException) when (child.HasExited) { }
                await child.WaitForExitAsync(CancellationToken.None);
            }
        }
    }

    private static async Task Cleanup(DirectoryInfo directory)
    {
        // Windows can briefly retain the killed writer's exclusive handle after exit.
        for (int attempt = 0; ; attempt++)
        {
            try { directory.Delete(recursive: true); return; }
            catch (DirectoryNotFoundException) { return; }
            catch (IOException) when (attempt < 8) { await Task.Delay(100); }
        }
    }

    private static async Task<string> Run(string root, string version, byte[] input, string mode, string destination,
                                          CancellationToken token)
    {
        var stage = Directory.CreateTempSubdirectory("PairStage-");
        bool published = false;
        DirectoryInfo? temporary = null;
        try
        {
            string job = stage.FullName;
            temporary = Directory.CreateTempSubdirectory("PairScratch-");
            string scratch = temporary.FullName;
            string cad = Path.Combine(job, "pair.step");
            string output = Path.Combine(job, "export");
            File.WriteAllBytes(cad, input);
#if PAIR_SUPERVISOR_TEST
            // Seed only the mock worker with a complete result from our first successful run.
            if (mode is not ("native" or "twin") && !mode.StartsWith("log-", StringComparison.Ordinal))
            {
                Directory.CreateDirectory(output);
                foreach (var path in Directory.GetFiles(Path.Combine(root, "first", "export")))
                {
                    var bytes = File.ReadAllBytes(path);
                    if (Path.GetFileName(path) == "pair.mm.json")
                    {
                        if (mode == "missing") continue;
                        if (mode is "partial" or "stall") bytes = "{"u8.ToArray();
                        if (mode == "empty") bytes = "{}"u8.ToArray();
                    }
                    if (mode == "image" && path.EndsWith(".OSD", StringComparison.Ordinal)) bytes[^1] ^= 1;
                    File.WriteAllBytes(Path.Combine(output, Path.GetFileName(path)), bytes);
                }
            }
#endif
            // Load rejects an existing read handle. Only pass a private snapshot to the child.
            Source(cad, Digest(input));
            await Execute(job, scratch, version, mode, token);
            foreach (string dir in new[] { job, output, scratch })
                if (File.GetAttributes(dir).HasFlag(FileAttributes.ReparsePoint)) throw new IOException("Link");
            Source(cad, Digest(input));
            string manifest = Path.Combine(output, "pair.mm.json");
            string held = Path.Combine(scratch, "candidate");
            File.Move(manifest, held);
            byte[] candidate = StepPairProbe.Read(new FileInfo(held));
            var shape = StepPairProbe.Shape(version, mode == "twin");
            byte[] rebuilt = StepPairProbe.BuildManifest(job, output, shape.Models, shape.Nodes);
            if (!candidate.AsSpan().SequenceEqual(rebuilt)) throw new InvalidDataException("Manifest mismatch");
            string result = Summary(Path.Combine(root, destination, "export", "pair.mm.json"), input, candidate);
            File.Move(held, manifest);
            await Cleanup(temporary);
            temporary = null;
            token.ThrowIfCancellationRequested();
            Directory.Move(job, Path.Combine(root, destination));
            published = true;
            return result;
        }
        finally
        {
            try { if (temporary != null) await Cleanup(temporary); }
            finally { if (!published) await Cleanup(stage); }
        }
    }

#if PAIR_SUPERVISOR_TEST
    // Test build only. Generate diagnostics alongside a fresh native Pair before the parent's checks.
    private static int WithLog(string version, string mode)
    {
        if (StepPairProbe.Main([version]) != 0) return 1;
        int count = mode switch { "log-one" => 1, "log-limit" => 65536, "log-over" => 65537, _ => 0 };
        string job = Environment.CurrentDirectory;
        string output = Path.Combine(job, "export");
        using (var stream = new FileStream(Path.Combine(job, "LogSTEP.txt"), FileMode.CreateNew))
        using (var log = new StreamWriter(stream))
            for (int i = 0; i < count; i++) log.WriteLine("ERR: PRIVATE");
        string path = Path.Combine(output, "pair.mm.json");
        File.Delete(path);
        File.WriteAllBytes(path, StepPairProbe.BuildManifest(job, output, 2, version == "19" ? 4 : 6));
        return 0;
    }

    private static int Simulate(string mode)
    {
        string manifest = Path.Combine("export", "pair.mm.json");
        switch (mode)
        {
            case "exit": return 37; // Even a complete result cannot override failure.
            case "stall":
                using (File.Open(manifest, FileMode.Open, FileAccess.Read, FileShare.None))
                {
                    Console.WriteLine("Locked");
                    Console.Out.Flush();
                    Thread.Sleep(TimeSpan.FromMinutes(2));
                }
                return 38;
            case "missing" or "partial" or "empty" or "image": break;
            default: return 2;
        }
        return 0;
    }

    private static async Task Controls(string root, string version, byte[] input, CancellationToken token)
    {
        await Run(root, version, input, "native", "first", token);
        foreach (string mode in new[] { "exit", "stall", "missing", "partial", "empty", "image" })
        {
            try
            {
                await Run(root, version, input, mode, "rejected", token);
                throw new InvalidOperationException("Published " + mode);
            }
            catch (Exception ex) when (mode switch
            {
                "exit" => ex is IOException { Message: "Child exit 37" },
                "stall" => ex is TimeoutException { Message: "Child timeout" },
                "missing" => ex is FileNotFoundException,
                _ => ex is InvalidDataException { Message: "Manifest mismatch" }
            })
            {
                if (Directory.Exists(Path.Combine(root, "rejected"))) throw;
                Console.WriteLine("Rejected " + mode);
            }
        }
    }
#endif

    internal static async Task<int> Main(string[] args)
    {
        try { return await Dispatch(args); }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex.GetType().Name + ": " + ex.Message);
            return 1;
        }
    }

    private static async Task<int> Dispatch(string[] args)
    {
        if (!OperatingSystem.IsWindows()) return 2;
        if (args is ["--child", "19" or "20", "native"]) return StepPairProbe.Main([args[1]]);
        if (args is ["--child", "19" or "20", "twin"]) return StepPairProbe.Main([args[1], "twin"]);
        string mode = "native";
#if PAIR_SUPERVISOR_TEST
        bool pause = args is ["--import", "19" or "20", _, "pause"];
        if (pause) args = args[..3];
        if (args is ["--child", "19" or "20", "log-one" or "log-limit" or "log-over"])
            return WithLog(args[1], args[2]);
        if (args is ["--child", "19" or "20", _]) return Simulate(args[2]);
        if (args is ["--import", "19" or "20", _, "log-one" or "log-limit" or "log-over"])
        {
            mode = args[3];
            args = args[..3];
        }
#endif
        bool import = args is ["--import", "19" or "20", _];
        if (!import && args is not ["19" or "20"]) return 2;
        string version = import ? args[1] : args[0];
        string root = Environment.CurrentDirectory;
        string source = Path.Combine(root, "pair.step");
        if (Directory.EnumerateFileSystemEntries(root).Count() != 1) return 2;
        byte[] input = Source(source, import ? args[2] : null);
        if (import && StepPairProbe.IsTwin(args[2]))
        {
            if (mode != "native") return 2; // The generated log controls are Pair-only.
            mode = "twin";
        }
        using var deadline = new CancellationTokenSource(TimeSpan.FromSeconds(150));
#if PAIR_SUPERVISOR_TEST
        if (pause)
        {
            Console.Error.WriteLine("Snapshot ready");
            Console.Error.Flush();
            if (await Task.Run(Console.ReadLine).WaitAsync(TimeSpan.FromSeconds(15)) != "continue") return 2;
        }
        if (!import) await Controls(root, version, input, deadline.Token);
#endif
        string result = await Run(root, version, input, mode, "ready", deadline.Token);
        Console.WriteLine(import ? result : "Ready");
        return 0;
    }
}
