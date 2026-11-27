using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.RegularExpressions;
using BepInEx;
using BepInEx.Configuration;
using BepInEx.Logging;
using UnityEngine;

namespace SoundSwapperVolume
{
    /// <summary>
    /// Legge i pacchetti di suoni installati (sound_pack.json + replacers) e crea un cursore di volume per ogni
    /// suono sostituito. REPOConfig mostra i cursori nel menu in gioco.
    /// Come SoundAPI espone i suoni (visto nel log):
    ///  - AudioSource.clip restituisce il clip ORIGINALE (AudioClipSpoofing);
    ///  - il clip sostitutivo caricato si chiama "&lt;nome pacchetto&gt; &lt;nome originale&gt;" (o ha il nome del file).
    /// Il volume si applica SOLO all'audio del clip sostitutivo: il volume delle sorgenti resta al gioco (che lo
    /// riporta gradualmente al suo valore, quindi toccarlo da fuori moltiplicava l'effetto).
    /// </summary>
    [BepInPlugin(Guid, PluginName, PluginVersion)]
    public class Plugin : BaseUnityPlugin
    {
        public const string Guid = "soundswapper.volume";
        public const string PluginName = "SoundSwapper Volume";
        public const string PluginVersion = "1.0.7";
        private const int SettingsVersion = 3;         // cambia significato dei valori: alla prima volta si riparte da 0
        internal const float MinDb = -24f;
        internal const float MaxDb = 12f;

        internal static ManualLogSource Log;
        internal static ConfigFile Cfg;
        internal static ConfigEntry<float> Master;
        internal static ConfigEntry<bool> Diagnostics;
        // nome del suono originale (minuscolo) -> cursore
        internal static readonly Dictionary<string, ConfigEntry<float>> PerClip = new Dictionary<string, ConfigEntry<float>>();
        // nome del file sostitutivo senza estensione (minuscolo) -> nome del suono originale (minuscolo)
        internal static readonly Dictionary<string, string> StemToClip = new Dictionary<string, string>();

        private static readonly Regex Replacement = new Regex(
            "\"matches\"\\s*:\\s*\"([^\"]+)\"[\\s\\S]*?\"sound\"\\s*:\\s*\"([^\"]+)\"", RegexOptions.Compiled);

        private void Awake()
        {
            Log = Logger;
            Cfg = Config;
            var range = new AcceptableValueRange<float>(MinDb, MaxDb);
            Master = Config.Bind("Generale", "Volume generale (dB)", 0f, new ConfigDescription(
                "Si somma al volume di ogni suono sostituito.", range));
            Diagnostics = Config.Bind("Interno", "Diagnostica nel log", true, new ConfigDescription(
                "Scrive nel log quali suoni trova e come li suona il gioco.", null, "HideFromREPOConfig"));
            var version = Config.Bind("Interno", "Versione impostazioni", 0, new ConfigDescription(
                "Non modificare.", null, "HideFromREPOConfig"));
            Master.SettingChanged += (s, e) => VolumeRunner.Dirty = true;

            try
            {
                ScanPacks(range);
            }
            catch (Exception e)
            {
                Log.LogError("Lettura dei pacchetti di suoni non riuscita: " + e);
            }

            if (version.Value < SettingsVersion)
            {
                SetAllToZero();
                version.Value = SettingsVersion;
                Log.LogInfo("Impostazioni portate alla nuova scala: tutti i volumi a 0 dB.");
            }
            ClearOrphans();

            var go = new GameObject("SoundSwapperVolume");
            DontDestroyOnLoad(go);
            go.hideFlags = HideFlags.HideAndDontSave;
            go.AddComponent<VolumeRunner>();
            Log.LogInfo($"{PluginName} {PluginVersion}: {PerClip.Count} suoni regolabili.");
        }

        private void ScanPacks(AcceptableValueRange<float> range)
        {
            foreach (var sp in Directory.GetFiles(Paths.PluginPath, "sound_pack.json", SearchOption.AllDirectories))
            {
                var repDir = Path.Combine(Path.GetDirectoryName(sp), "replacers");
                if (!Directory.Exists(repDir))
                    continue;
                foreach (var rj in Directory.GetFiles(repDir, "*.json", SearchOption.AllDirectories))
                {
                    string text;
                    try { text = File.ReadAllText(rj); }
                    catch { continue; }
                    foreach (Match m in Replacement.Matches(text))
                    {
                        var clip = m.Groups[1].Value;
                        var colon = clip.LastIndexOf(':');
                        if (colon >= 0)
                            clip = clip.Substring(colon + 1);
                        var key = clip.Trim().ToLowerInvariant();
                        var stem = Path.GetFileNameWithoutExtension(m.Groups[2].Value).ToLowerInvariant();
                        StemToClip[stem] = key;
                        if (PerClip.ContainsKey(key))
                            continue;
                        var entry = Config.Bind("Suoni", Clean(clip), 0f, new ConfigDescription(
                            $"Volume di \"{clip}\" in dB (0 = come nel file).", range));
                        entry.SettingChanged += (s, e) => VolumeRunner.Dirty = true;
                        PerClip[key] = entry;
                    }
                }
            }
        }

        /// <summary>Toglie dal file .cfg le voci delle versioni vecchie (per esempio le sezioni col nome del pacchetto).</summary>
        private void ClearOrphans()
        {
            try
            {
                var prop = typeof(ConfigFile).GetProperty("OrphanedEntries", BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public);
                if (prop?.GetValue(Config) is IDictionary orphans && orphans.Count > 0)
                {
                    orphans.Clear();
                    Config.Save();
                }
            }
            catch
            {
                // non essenziale
            }
        }

        internal static void SetAllToZero()
        {
            Master.Value = 0f;
            foreach (var e in PerClip.Values)
                e.Value = 0f;
            Cfg.Save();
            VolumeRunner.Dirty = true;
        }

        private static string Clean(string s)
        {
            foreach (var c in new[] { '=', '\n', '\t', '\\', '"', '\'', '[', ']' })
                s = s.Replace(c, ' ');
            return s.Trim();
        }

        /// <summary>
        /// Suono a cui appartiene un clip, o null. ours=true se e' il clip sostitutivo (nome del file oppure
        /// "pacchetto + nome originale"), false se ha il nome dell'originale.
        /// </summary>
        internal static string KeyOf(string clipName, out bool ours)
        {
            ours = false;
            if (string.IsNullOrEmpty(clipName))
                return null;
            var low = clipName.Trim().ToLowerInvariant();
            if (PerClip.ContainsKey(low))
                return low;
            ours = true;
            if (StemToClip.TryGetValue(Path.GetFileNameWithoutExtension(low), out var key))
                return key;
            foreach (var k in PerClip.Keys)
                if (low.EndsWith(" " + k))
                    return k;
            ours = false;
            return null;
        }

        /// <summary>Guadagno lineare: volume generale + volume del suono, in dB.</summary>
        internal static float GainFor(string key)
        {
            var db = Master.Value + (PerClip.TryGetValue(key, out var e) ? e.Value : 0f);
            return Mathf.Pow(10f, db / 20f);
        }
    }

    /// <summary>Trova i clip sostitutivi e ne riscala l'audio (con un limitatore che non crepita).</summary>
    internal class VolumeRunner : MonoBehaviour
    {
        internal static bool Dirty;

        private class ClipState
        {
            public string Key;
            public float[] Original;
            public float Applied = 1f;
        }

        private readonly Dictionary<AudioClip, ClipState> clips = new Dictionary<AudioClip, ClipState>();
        private readonly HashSet<int> seen = new HashSet<int>();
        private readonly HashSet<string> logged = new HashSet<string>();
        private float nextClipScan;
        private float nextSourceScan;

        private void Start()
        {
            Plugin.Log.LogInfo("Attivo: cerco i suoni sostituiti.");
        }

        private void Update()
        {
            var now = Time.unscaledTime;
            if (now >= nextClipScan)
            {
                nextClipScan = now + 1f;
                ScanClips();
            }
            if (Plugin.Diagnostics.Value && now >= nextSourceScan)
            {
                nextSourceScan = now + 1f;
                LogPlayingSources();
            }
            if (Dirty)
            {
                Dirty = false;
                foreach (var kv in clips)
                    Apply(kv.Key, kv.Value);
                Plugin.Log.LogInfo("Volumi aggiornati.");
            }
        }

        private void ScanClips()
        {
            foreach (var clip in Resources.FindObjectsOfTypeAll<AudioClip>())
            {
                if (clip == null || !seen.Add(clip.GetInstanceID()))
                    continue;
                var key = Plugin.KeyOf(clip.name, out var ours);
                if (key != null && ours)
                    Track(clip, key);
                else if (string.IsNullOrEmpty(clip.name))
                    seen.Remove(clip.GetInstanceID());          // SoundAPI gli da' il nome quando lo usa: lo ricontrollo
            }
        }

        private void LogPlayingSources()
        {
            foreach (var src in FindObjectsOfType<AudioSource>())
            {
                if (!src.isPlaying || src.clip == null)
                    continue;
                var key = Plugin.KeyOf(src.clip.name, out _);
                if (key == null || !logged.Add(key + "|" + src.GetInstanceID()))
                    continue;
                var mixer = src.outputAudioMixerGroup != null ? src.outputAudioMixerGroup.name : "nessuno";
                var found = clips.Values.Any(c => c.Key == key);
                Plugin.Log.LogInfo($"[diagnostica] '{key}' suona: volume sorgente={src.volume:F2} mixer={mixer} " +
                                   $"| clip sostitutivo trovato={found} guadagno={Plugin.GainFor(key):F2}");
            }
        }

        private void Track(AudioClip clip, string key)
        {
            if (clip.loadType != AudioClipLoadType.DecompressOnLoad || clip.samples <= 0)
            {
                Plugin.Log.LogWarning($"'{clip.name}' ({clip.loadType}) non si puo' modificare: volume non regolabile.");
                return;
            }
            var data = new float[clip.samples * clip.channels];
            try
            {
                if (!clip.GetData(data, 0))
                    return;
            }
            catch (Exception e)
            {
                Plugin.Log.LogWarning($"Non posso leggere '{clip.name}': {e.Message}");
                return;
            }
            var st = new ClipState { Key = key, Original = data };
            clips[clip] = st;
            Plugin.Log.LogInfo($"Trovato '{key}': clip '{clip.name}' {clip.length:F1}s -> volume regolabile.");
            Apply(clip, st);
        }

        private static void Apply(AudioClip clip, ClipState st)
        {
            if (clip == null)
                return;
            var gain = Plugin.GainFor(st.Key);
            if (Mathf.Abs(gain - st.Applied) < 0.0005f)
                return;
            clip.SetData(Limit(st.Original, clip.channels, clip.frequency, gain), 0);
            st.Applied = gain;
        }

        /// <summary>
        /// Moltiplica per gain e, dove i picchi supererebbero 0,95, abbassa il volume in modo graduale
        /// (5 ms prima del picco, risale in 150 ms): niente crepitii come col taglio campione per campione.
        /// </summary>
        private static float[] Limit(float[] src, int channels, int freq, float gain)
        {
            const float ceiling = 0.95f;
            var frames = src.Length / channels;
            var g = new float[frames];
            var any = false;
            for (var f = 0; f < frames; f++)
            {
                var peak = 0f;
                for (var c = 0; c < channels; c++)
                {
                    var a = Math.Abs(src[f * channels + c] * gain);
                    if (a > peak)
                        peak = a;
                }
                g[f] = peak > ceiling ? ceiling / peak : 1f;
                any |= g[f] < 1f;
            }
            if (any)
            {
                var attackStep = 1f / Math.Max(1, (int)(0.005f * freq));
                for (var f = frames - 2; f >= 0; f--)
                    g[f] = Math.Min(g[f], g[f + 1] + attackStep);
                var releaseStep = 1f / Math.Max(1, (int)(0.15f * freq));
                for (var f = 1; f < frames; f++)
                    g[f] = Math.Min(g[f], g[f - 1] + releaseStep);
            }
            var outp = new float[src.Length];
            for (var f = 0; f < frames; f++)
            {
                var k = gain * g[f];
                for (var c = 0; c < channels; c++)
                    outp[f * channels + c] = src[f * channels + c] * k;
            }
            return outp;
        }
    }
}
