import type { HubSettings } from './config.ts';

export class VoiceNotFoundError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'VoiceNotFoundError';
  }
}

export interface VoiceInfo {
  id: string;
  engine: 'supertonic';
  gender: 'female' | 'male';
}

export interface ResolvedVoice {
  engine: 'supertonic';
  key: string;
  pitch: number;
  speed: number;
  name: string;
  gender: 'female' | 'male';
}

export const BASE_VOICES: VoiceInfo[] = [
  { id: 'F1', engine: 'supertonic', gender: 'female' },
  { id: 'F2', engine: 'supertonic', gender: 'female' },
  { id: 'F3', engine: 'supertonic', gender: 'female' },
  { id: 'F4', engine: 'supertonic', gender: 'female' },
  { id: 'F5', engine: 'supertonic', gender: 'female' },
  { id: 'M1', engine: 'supertonic', gender: 'male' },
  { id: 'M2', engine: 'supertonic', gender: 'male' },
  { id: 'M3', engine: 'supertonic', gender: 'male' },
  { id: 'M4', engine: 'supertonic', gender: 'male' },
  { id: 'M5', engine: 'supertonic', gender: 'male' },
];

const BASE_SET = new Set(BASE_VOICES.map((v) => v.id));

export function listVoicePresets(settings: HubSettings) {
  return Object.entries(settings.tts.presets).map(([id, preset]) => {
    try {
      resolveVoice(settings, id);
      return { id, ...preset, ok: true };
    } catch (e) {
      return { id, ...preset, ok: false, error: e instanceof Error ? e.message : String(e) };
    }
  });
}

const MAX_BLEND_CACHE = 64;
const blendCache = new Map<string, { key: string; gender: 'female' | 'male' }>();

export function getBlendCacheSize(): number {
  return blendCache.size;
}

export function clearBlendCache(): void {
  blendCache.clear();
}

export function resolveVoice(
  settings: HubSettings,
  voiceId?: string | null,
  overridePitch?: number | null,
  overrideSpeed?: number | null,
): ResolvedVoice {
  const raw = (voiceId || settings.tts.default_voice || 'M1').trim();
  const preset = settings.tts.presets[raw] || settings.tts.presets[raw.toLowerCase()];
  if (preset) {
    const base = resolveVoice(settings, preset.voice);
    return {
      ...base,
      name: raw,
      pitch: clamp(overridePitch ?? preset.pitch ?? 1.0, 0.7, 1.4),
      speed: clamp(overrideSpeed ?? preset.speed ?? settings.tts.speed, 0.7, 2.0),
      gender: preset.gender === 'female' ? 'female' : base.gender,
    };
  }
  if (raw.toLowerCase().startsWith('piper:')) {
    throw new VoiceNotFoundError(`Nieznany głos Piper (opcjonalny pakiet nie jest zainstalowany): ${raw}`);
  }
  const parts = raw
    .split('+')
    .map((p) => p.trim())
    .filter(Boolean);
  if (!parts.length) {
    throw new VoiceNotFoundError('Pusty voice_id.');
  }
  const weights: Array<[string, number]> = [];
  for (const part of parts) {
    const [nameRaw, weightRaw] = part.split(':');
    const name = nameRaw.trim().toUpperCase();
    if (!BASE_SET.has(name)) {
      throw new VoiceNotFoundError(
        `Nieznany głos: ${name}. Dostępne: ${BASE_VOICES.map((v) => v.id).join(', ')} oraz presety: ${Object.keys(settings.tts.presets).join(', ')}`,
      );
    }
    const w = weightRaw !== undefined ? Number(weightRaw) : 1.0;
    if (!Number.isFinite(w) || w <= 0) {
      throw new VoiceNotFoundError(`Zła waga w '${part}' (np. F2:0.7+F4:0.3).`);
    }
    weights.push([name, w]);
  }
  const first = weights[0][0];
  const canonicalKey = weights.length === 1 ? first : weights.map(([n, w]) => `${n}:${w}`).join('+');
  let gender: 'female' | 'male' = first.startsWith('F') ? 'female' : 'male';

  if (weights.length > 1) {
    const cached = blendCache.get(canonicalKey);
    if (cached) {
      blendCache.delete(canonicalKey);
      blendCache.set(canonicalKey, cached);
      gender = cached.gender;
    } else {
      if (blendCache.size >= MAX_BLEND_CACHE) {
        const oldestKey = blendCache.keys().next().value;
        if (oldestKey !== undefined) blendCache.delete(oldestKey);
      }
      blendCache.set(canonicalKey, { key: canonicalKey, gender });
    }
  }

  return {
    engine: 'supertonic',
    key: canonicalKey,
    name: raw,
    pitch: clamp(overridePitch ?? 1.0, 0.7, 1.4),
    speed: clamp(overrideSpeed ?? settings.tts.speed, 0.7, 2.0),
    gender,
  };
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.max(lo, Math.min(hi, v));
}

/**
 * Generates a valid, browser-decodable PCM16 mono WAV buffer in memory.
 * Used in cloud preview environments where local Supertonic ONNX model weights are absent.
 */
export function synthesizeMockWav(
  text: string,
  voice: ResolvedVoice,
): { wav: Buffer; sampleRate: number; durationMs: number } {
  const sampleRate = 22050;
  const cleaned = text.trim();
  if (!cleaned) {
    return { wav: buildWavBuffer(new Int16Array(0), sampleRate), sampleRate, durationMs: 0 };
  }
  // Brief, pleasant, low-volume syllabic cadence scaled to sentence length (0.35s - 1.4s)
  const durationSec = clamp(0.28 + cleaned.length * 0.012 / voice.speed, 0.35, 1.4);
  const numSamples = Math.floor(sampleRate * durationSec);
  const pcm = new Int16Array(numSamples);

  const baseFreq = (voice.gender === 'female' ? 235 : 138) * voice.pitch;
  const syllables = Math.max(2, Math.min(8, Math.ceil(cleaned.length / 10)));

  for (let i = 0; i < numSamples; i++) {
    const t = i / sampleRate;
    const progress = t / durationSec;
    const fade = Math.min(1, progress * 14, (1 - progress) * 14);
    const sylEnv = 0.55 + 0.45 * Math.sin(progress * syllables * Math.PI * 2);
    const freq = baseFreq * (1 + 0.06 * Math.sin(progress * Math.PI * 3));
    const sample =
      (Math.sin(2 * Math.PI * freq * t) * 0.55 +
        Math.sin(2 * Math.PI * freq * 2 * t) * 0.25 +
        Math.sin(2 * Math.PI * freq * 3 * t) * 0.1) *
      0.16 *
      fade *
      sylEnv;
    pcm[i] = Math.max(-32767, Math.min(32767, Math.round(sample * 32767)));
  }

  return {
    wav: buildWavBuffer(pcm, sampleRate),
    sampleRate,
    durationMs: Math.round(durationSec * 1000),
  };
}

function buildWavBuffer(pcm: Int16Array, sampleRate: number): Buffer {
  const dataSize = pcm.byteLength;
  const buf = Buffer.alloc(44 + dataSize);
  buf.write('RIFF', 0);
  buf.writeUInt32LE(36 + dataSize, 4);
  buf.write('WAVE', 8);
  buf.write('fmt ', 12);
  buf.writeUInt32LE(16, 16); // PCM chunk size
  buf.writeUInt16LE(1, 20); // PCM format
  buf.writeUInt16LE(1, 22); // mono
  buf.writeUInt32LE(sampleRate, 24);
  buf.writeUInt32LE(sampleRate * 2, 28); // byte rate
  buf.writeUInt16LE(2, 32); // block align
  buf.writeUInt16LE(16, 34); // bits per sample
  buf.write('data', 36);
  buf.writeUInt32LE(dataSize, 40);
  Buffer.from(pcm.buffer, pcm.byteOffset, pcm.byteLength).copy(buf, 44);
  return buf;
}
