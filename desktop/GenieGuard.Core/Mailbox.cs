using System;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Amazon;
using Amazon.Runtime;
using Amazon.S3;
using Amazon.S3.Model;
using Newtonsoft.Json.Linq;

namespace GenieGuard.Core
{
    /// <summary>The S3 mailbox shared with the central AI Support Service (TECHNICAL_WORKFLOW §7.1).</summary>
    public interface IMailbox
    {
        Task PutAsync(string key, byte[] data, string contentType, CancellationToken ct);
        /// <summary>Returns null when the object does not exist (yet).</summary>
        Task<string?> GetTextAsync(string key, CancellationToken ct);
    }

    public static class MailboxKeys
    {
        public static string IncomingLog(string runId) => $"incidents/incoming/{runId}/log.txt";
        public static string IncomingMeta(string runId) => $"incidents/incoming/{runId}/meta.json";
        public static string Status(string runId) => $"incidents/status/{runId}.json";
        public static string Outcome(string runId) => $"incidents/outcome/{runId}.json";
        public static string Submitted(string runId) => $"incidents/submitted/{runId}.json";
        public const string Dependencies = "status/dependencies.json";
    }

    public sealed class FolderMailbox : IMailbox
    {
        readonly string _root;
        public FolderMailbox(string root) { _root = root; }

        string PathFor(string key)
        {
            if (key.Contains("..") || Path.IsPathRooted(key)) throw new ArgumentException("invalid key");
            return Path.Combine(_root, key.Replace('/', Path.DirectorySeparatorChar));
        }

        public Task PutAsync(string key, byte[] data, string contentType, CancellationToken ct)
        {
            var p = PathFor(key);
            Directory.CreateDirectory(Path.GetDirectoryName(p)!);
            var tmp = p + ".tmp";
            File.WriteAllBytes(tmp, data);
            if (File.Exists(p)) File.Delete(p);
            File.Move(tmp, p);
            return Task.CompletedTask;
        }

        public Task<string?> GetTextAsync(string key, CancellationToken ct)
        {
            var p = PathFor(key);
            return Task.FromResult(File.Exists(p) ? File.ReadAllText(p) : null);
        }
    }

    public sealed class S3Mailbox : IMailbox
    {
        readonly IAmazonS3 _s3;
        readonly string _bucket, _prefix;

        public S3Mailbox(IAmazonS3 s3, string bucket, string prefix)
        {
            _s3 = s3; _bucket = bucket; _prefix = prefix ?? "";
        }

        public static S3Mailbox Create(MailboxConfig cfg, AWSCredentials credentials)
        {
            var s3cfg = new AmazonS3Config
            {
                RegionEndpoint = string.IsNullOrEmpty(cfg.Region) ? RegionEndpoint.USEast1 : RegionEndpoint.GetBySystemName(cfg.Region),
                Timeout = TimeSpan.FromSeconds(cfg.TimeoutSeconds),
                MaxErrorRetry = 2,
            };
            return new S3Mailbox(new AmazonS3Client(credentials, s3cfg), cfg.Bucket, cfg.Prefix);
        }

        public async Task PutAsync(string key, byte[] data, string contentType, CancellationToken ct)
        {
            using var ms = new MemoryStream(data);
            await _s3.PutObjectAsync(new PutObjectRequest
            {
                BucketName = _bucket, Key = _prefix + key, InputStream = ms, ContentType = contentType,
                ServerSideEncryptionMethod = ServerSideEncryptionMethod.AES256,
            }, ct).ConfigureAwait(false);
        }

        public async Task<string?> GetTextAsync(string key, CancellationToken ct)
        {
            try
            {
                using var resp = await _s3.GetObjectAsync(_bucket, _prefix + key, ct).ConfigureAwait(false);
                using var reader = new StreamReader(resp.ResponseStream, Encoding.UTF8);
                return await reader.ReadToEndAsync().ConfigureAwait(false);
            }
            catch (AmazonS3Exception e) when (e.StatusCode == System.Net.HttpStatusCode.NotFound
                                               || e.StatusCode == System.Net.HttpStatusCode.Forbidden)
            {
                return null; // not written yet (a write-only key may also get 403 for missing objects)
            }
        }
    }

    /// <summary>Gets short-lived S3 keys from the Genie server with the passkey (same mechanism the bots use).</summary>
    public static class CredentialFactory
    {
        public static async Task<AWSCredentials> GetAsync(CredentialsConfig cfg, HttpClient http, CancellationToken ct)
        {
            if (cfg.Mode == "default")
                return FallbackCredentialsFactory.GetCredentials();
            if (string.IsNullOrEmpty(cfg.Url))
                throw new InvalidOperationException("Credentials.Url is not configured");

            var passkey = ReadSecret(cfg.PasskeySource);
            var body = new JObject { [cfg.PasskeyField] = passkey };
            using var req = new HttpRequestMessage(new HttpMethod(cfg.Method), cfg.Url)
            {
                Content = new StringContent(body.ToString(), Encoding.UTF8, "application/json"),
            };
            using var resp = await http.SendAsync(req, ct).ConfigureAwait(false);
            if (!resp.IsSuccessStatusCode)
                throw new InvalidOperationException($"Genie server returned HTTP {(int)resp.StatusCode} for S3 keys");
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync().ConfigureAwait(false));
            string Field(string name) => json.SelectToken(name)?.ToString() ?? "";
            var access = Field(cfg.AccessKeyField);
            var secret = Field(cfg.SecretKeyField);
            var token = Field(cfg.SessionTokenField);
            if (access.Length == 0 || secret.Length == 0)
                throw new InvalidOperationException("Genie server response has no S3 keys");
            return token.Length > 0 ? new SessionAWSCredentials(access, secret, token) : new BasicAWSCredentials(access, secret);
        }

        public static string ReadSecret(string source)
        {
            if (source.StartsWith("env:", StringComparison.OrdinalIgnoreCase))
                return Environment.GetEnvironmentVariable(source.Substring(4)) ?? "";
            if (source.StartsWith("file:", StringComparison.OrdinalIgnoreCase))
            {
                var path = Environment.ExpandEnvironmentVariables(source.Substring(5));
                return File.Exists(path) ? File.ReadAllText(path).Trim() : "";
            }
            return "";
        }
    }
}
