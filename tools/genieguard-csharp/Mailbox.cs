// The S3 mailbox shared with Genie Pulse. Same three calls as tools/genieguard-node/store.js.
using System.Text;
using Amazon.S3;
using Amazon.S3.Model;

namespace Genie.Guard;

public interface IMailbox
{
    Task PutAsync(string key, byte[] body, CancellationToken ct = default);
    Task<byte[]?> GetAsync(string key, CancellationToken ct = default);
    string Where { get; }
}

public static class MailboxExtensions
{
    public static Task PutTextAsync(this IMailbox m, string key, string text, CancellationToken ct = default) =>
        m.PutAsync(key, Encoding.UTF8.GetBytes(text), ct);

    public static async Task<string?> GetTextAsync(this IMailbox m, string key, CancellationToken ct = default) =>
        await m.GetAsync(key, ct) is { } b ? Encoding.UTF8.GetString(b) : null;
}

/// <summary>A folder – Genie Pulse's local storage (GENIE_STORAGE_BACKEND=local), for testing on one PC.</summary>
public sealed class FolderMailbox(string root) : IMailbox
{
    public string Where => Path.GetFullPath(root);

    string PathOf(string key)
    {
        if (key.Contains("..") || Path.IsPathRooted(key)) throw new ArgumentException($"bad key {key}");
        return Path.Combine(root, key.Replace('/', Path.DirectorySeparatorChar));
    }

    public async Task PutAsync(string key, byte[] body, CancellationToken ct = default)
    {
        var p = PathOf(key);
        Directory.CreateDirectory(Path.GetDirectoryName(p)!);
        await File.WriteAllBytesAsync(p + ".part", body, ct);
        File.Move(p + ".part", p, overwrite: true); // never half a file
    }

    public async Task<byte[]?> GetAsync(string key, CancellationToken ct = default) =>
        File.Exists(PathOf(key)) ? await File.ReadAllBytesAsync(PathOf(key), ct) : null;
}

/// <summary>The real bucket. Credentials come from the S3 keys the Genie server gives the wrapper (passkey) –
/// pass them in, never store them in a file. Use a key limited to incidents/ and status/ if possible.</summary>
public sealed class S3Mailbox(IAmazonS3 s3, string bucket, string prefix = "") : IMailbox
{
    public string Where => $"s3://{bucket}/{prefix}";

    public async Task PutAsync(string key, byte[] body, CancellationToken ct = default)
    {
        using var ms = new MemoryStream(body);
        await s3.PutObjectAsync(new PutObjectRequest { BucketName = bucket, Key = prefix + key, InputStream = ms }, ct);
    }

    public async Task<byte[]?> GetAsync(string key, CancellationToken ct = default)
    {
        try
        {
            using var r = await s3.GetObjectAsync(bucket, prefix + key, ct);
            using var ms = new MemoryStream();
            await r.ResponseStream.CopyToAsync(ms, ct);
            return ms.ToArray();
        }
        catch (AmazonS3Exception e) when (e.StatusCode == System.Net.HttpStatusCode.NotFound) { return null; }
    }
}

/// <summary>PC simulator (DEV / UAT): the same mailbox, reached through Genie Pulse with a short-lived simulator key
/// (Admin → Pilot control → PC simulator key) instead of S3 keys on the PC. Genie Pulse only lets through the files
/// in the contract, only for test users 452xxxx, and marks every run as simulated.</summary>
public sealed class PulseMailbox(HttpClient http, string baseUrl, string key) : IMailbox
{
    readonly string root = baseUrl.TrimEnd('/') + "/api/v1/sim-pc";
    public string Where => root + " (PC simulator)";

    HttpRequestMessage Req(HttpMethod m, string url)
    {
        var r = new HttpRequestMessage(m, url);
        r.Headers.Add("X-Genie-Sim-Key", key);
        return r;
    }

    public async Task PutAsync(string k, byte[] body, CancellationToken ct = default)
    {
        using var r = Req(HttpMethod.Put, $"{root}/object?key={Uri.EscapeDataString(k)}");
        r.Content = new ByteArrayContent(body);
        using var res = await http.SendAsync(r, ct);
        if (!res.IsSuccessStatusCode)
            throw new IOException($"Genie Pulse refused {k}: {(int)res.StatusCode} {await res.Content.ReadAsStringAsync(ct)}");
    }

    public async Task<byte[]?> GetAsync(string k, CancellationToken ct = default)
    {
        using var r = Req(HttpMethod.Get, $"{root}/object?key={Uri.EscapeDataString(k)}");
        using var res = await http.SendAsync(r, ct);
        if (res.StatusCode == System.Net.HttpStatusCode.NotFound) return null;
        if (!res.IsSuccessStatusCode)
            throw new IOException($"Genie Pulse refused {k}: {(int)res.StatusCode} {await res.Content.ReadAsStringAsync(ct)}");
        return await res.Content.ReadAsByteArrayAsync(ct);
    }
}
