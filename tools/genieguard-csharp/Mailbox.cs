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
