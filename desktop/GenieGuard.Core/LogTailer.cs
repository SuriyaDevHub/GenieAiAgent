using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;

namespace GenieGuard.Core
{
    /// <summary>
    /// Follows the bot's log file (written line by line in the task folder) without locking it.
    /// Only the part written during THIS run is considered and uploaded.
    /// </summary>
    public sealed class LogTailer
    {
        static readonly Regex RecordStart = new Regex(@"^(\d{1,2}/\d{1,2}/\d{4}\s+\d{1,2}:\d{2}:\d{2}|\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})", RegexOptions.Compiled);
        static readonly Regex ErrorLevel = new Regex(@"\[(ERROR|FATAL)\]", RegexOptions.Compiled);
        static readonly Regex InfoMessage = new Regex(@"\[(INFO|DEBUG|WARN|WARNING)\]\s*:?\s*(?<msg>.*?)\s*;?\s*$", RegexOptions.Compiled);
        static readonly Regex VersionRe = new Regex(@"Version\s*:?\s*(?:Ver\.?\s*)?(?<v>\d+(?:\.\d+)+)", RegexOptions.Compiled | RegexOptions.IgnoreCase);

        readonly string _folder, _pattern;
        readonly DateTime _runStartedUtc;
        readonly IReadOnlyList<string> _writeMarkers;
        readonly Dictionary<string, long> _startOffsets = new Dictionary<string, long>(StringComparer.OrdinalIgnoreCase);
        string? _file;
        long _position;
        string _partial = "";

        public DateTime LastActivityUtc { get; private set; }
        public int Lines { get; private set; }
        public int ErrorCount { get; private set; }
        public DateTime? LastErrorUtc { get; private set; }
        /// <summary>True while the most recent log record (ignoring stack-trace lines) is an ERROR/FATAL.</summary>
        public bool LastRecordIsError { get; private set; }
        public string LastStep { get; private set; } = "";
        public string BotVersion { get; private set; } = "";
        public bool WriteStepReached { get; private set; }
        public string? CurrentFile => _file;

        public LogTailer(string folder, string pattern, DateTime runStartedUtc, IEnumerable<string> writeMarkers)
        {
            _folder = folder; _pattern = string.IsNullOrEmpty(pattern) ? "*.log" : pattern;
            _runStartedUtc = runStartedUtc; LastActivityUtc = runStartedUtc;
            _writeMarkers = writeMarkers.Where(m => !string.IsNullOrWhiteSpace(m)).ToList();
            // remember how big existing logs were, so a log appended across runs is only read from here on
            foreach (var f in Files()) _startOffsets[f.FullName] = f.Length;
        }

        IEnumerable<FileInfo> Files() =>
            Directory.Exists(_folder) ? new DirectoryInfo(_folder).GetFiles(_pattern) : Enumerable.Empty<FileInfo>();

        /// <summary>Read whatever was appended since the last call. Returns the number of new lines.</summary>
        public int Poll(DateTime nowUtc)
        {
            var newest = Files().Where(f => f.LastWriteTimeUtc >= _runStartedUtc.AddSeconds(-2) || _startOffsets.ContainsKey(f.FullName))
                                .OrderByDescending(f => f.LastWriteTimeUtc).FirstOrDefault();
            if (newest == null) return 0;
            if (!string.Equals(newest.FullName, _file, StringComparison.OrdinalIgnoreCase))
            {
                if (_file != null && newest.LastWriteTimeUtc < _runStartedUtc) return 0;
                _file = newest.FullName;
                _position = _startOffsets.TryGetValue(_file, out var off) ? off : 0;
                _partial = "";
            }
            string chunk;
            using (var fs = new FileStream(_file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
            {
                if (fs.Length < _position) _position = 0; // log was rotated / truncated
                if (fs.Length == _position) return 0;
                fs.Seek(_position, SeekOrigin.Begin);
                var buf = new byte[fs.Length - _position];
                var read = fs.Read(buf, 0, buf.Length);
                _position += read;
                chunk = Encoding.UTF8.GetString(buf, 0, read);
            }
            var text = _partial + chunk;
            var parts = text.Split('\n');
            _partial = parts[parts.Length - 1];
            var lines = parts.Take(parts.Length - 1).Select(l => l.TrimEnd('\r').TrimStart('\uFEFF')).ToList();
            foreach (var line in lines) Inspect(line, nowUtc);
            if (lines.Count > 0) LastActivityUtc = nowUtc;
            Lines += lines.Count;
            return lines.Count;
        }

        void Inspect(string line, DateTime nowUtc)
        {
            if (!RecordStart.IsMatch(line)) return; // continuation (stack trace)
            if (ErrorLevel.IsMatch(line)) { ErrorCount++; LastErrorUtc = nowUtc; LastRecordIsError = true; return; }
            LastRecordIsError = false;
            var m = InfoMessage.Match(line);
            if (!m.Success) return;
            var msg = m.Groups["msg"].Value;
            if (BotVersion.Length == 0) { var v = VersionRe.Match(msg); if (v.Success) BotVersion = v.Groups["v"].Value; }
            LastStep = msg.Length > 300 ? msg.Substring(0, 300) : msg;
            if (!WriteStepReached && _writeMarkers.Any(w => msg.IndexOf(w, StringComparison.OrdinalIgnoreCase) >= 0))
                WriteStepReached = true;
        }

        /// <summary>The part of the log written during this run (last maxBytes only).</summary>
        public byte[] ReadRunLog(long maxBytes)
        {
            if (_file == null || !File.Exists(_file)) return Array.Empty<byte>();
            using var fs = new FileStream(_file, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            var start = _startOffsets.TryGetValue(_file, out var off) && off <= fs.Length ? off : 0;
            start = Math.Max(start, fs.Length - maxBytes);
            fs.Seek(start, SeekOrigin.Begin);
            var buf = new byte[fs.Length - start];
            var n = fs.Read(buf, 0, buf.Length);
            return n == buf.Length ? buf : buf.Take(n).ToArray();
        }
    }
}
