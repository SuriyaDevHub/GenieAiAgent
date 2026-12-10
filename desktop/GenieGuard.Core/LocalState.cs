using System;
using System.Collections.Generic;
using System.IO;
using Newtonsoft.Json;

namespace GenieGuard.Core
{
    /// <summary>
    /// Remembers the last failed run per task on this PC (%LOCALAPPDATA%\GenieGuard\state.json), so when the user
    /// relaunches the task later from the wrapper, the new run is linked as the rerun of that failure.
    /// </summary>
    public sealed class LocalState
    {
        readonly string _path;
        public LocalState(string path) { _path = path; }

        public sealed class LastFailure
        {
            public string RunId { get; set; } = "";
            public DateTime AtUtc { get; set; }
            public int Reruns { get; set; }
        }

        Dictionary<string, LastFailure> Load()
        {
            try
            {
                return File.Exists(_path)
                    ? JsonConvert.DeserializeObject<Dictionary<string, LastFailure>>(File.ReadAllText(_path)) ?? new Dictionary<string, LastFailure>()
                    : new Dictionary<string, LastFailure>();
            }
            catch (Exception) { return new Dictionary<string, LastFailure>(); } // corrupt state must never block a run
        }

        void Save(Dictionary<string, LastFailure> d)
        {
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(_path)!);
                File.WriteAllText(_path, JsonConvert.SerializeObject(d, Formatting.Indented));
            }
            catch (Exception) { /* best effort */ }
        }

        public LastFailure? Pending(string task, DateTime nowUtc, TimeSpan within)
        {
            var d = Load();
            return d.TryGetValue(task, out var f) && nowUtc - f.AtUtc <= within ? f : null;
        }

        public void SetFailure(string task, string runId, DateTime nowUtc, int reruns)
        {
            var d = Load();
            d[task] = new LastFailure { RunId = runId, AtUtc = nowUtc, Reruns = reruns };
            Save(d);
        }

        public void Clear(string task)
        {
            var d = Load();
            if (d.Remove(task)) Save(d);
        }
    }
}
