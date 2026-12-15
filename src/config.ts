import fs from 'node:fs';
import path from 'node:path';
import { load as parseYaml } from 'js-yaml';

export interface VoicePresetCfg {
  voice: string;
  pitch?: number;
  speed?: number;
  gender?: string;
  age?: string | number;
  description?: string;
}

export interface HubSettings {
  server: {
    host: string;
    port: number;
    log_level: string;
  };
  security: {
    api_key: string | null;
    require_key_for_localhost: boolean;
    restrict_docs_and_playground_externally: boolean;
    redact_external_health: boolean;
    cors_origins: string[];
    cors_origin_regex: string | null;
    admin: {
      enabled: boolean;
      admin_key: string | null;
    };
  };
  stt: {
    engine: 'whisper' | 'parakeet';
    fallback: 'whisper' | 'parakeet' | null;
    whisper_language: string;
    use_vad: boolean;
    min_speech_ms: number;
  };
  tts: {
    engine: 'supertonic' | 'piper';
    fallback: 'piper' | null;
    default_voice: string;
    lang: string;
    steps: number;
    speed: number;
    default_format: 'wav' | 'ogg' | 'mp3';
    presets: Record<string, VoicePresetCfg>;
  };
  llm: {
    ollama_url: string;
    model: string;
    allow_runtime_model_switch: boolean;
    think: boolean | 'low' | 'medium' | 'high';
    num_ctx: number;
    temperature: number;
    num_predict: number;
  };
  memory: {
    chronicle_limit: number;
    npc_history_limit: number;
    turn_history_limit: number;
    npc_auto_summary: boolean;
    npc_summary_batch: number;
  };
  tunnel: {
    enabled: boolean;
  };
}

const DEFAULT_SETTINGS: HubSettings = {
  server: {
    host: '0.0.0.0',
    port: 3000,
    log_level: 'info',
  },
  security: {
    api_key: null,
    require_key_for_localhost: false,
    restrict_docs_and_playground_externally: true,
    redact_external_health: true,
    cors_origins: ['http://localhost', 'http://127.0.0.1'],
    cors_origin_regex: '^https?://(localhost|127\\.0\\.0\\.1)(:\\d+)?$|^https://([a-z0-9-]+\\.)*pages\\.dev$',
    admin: {
      enabled: false,
      admin_key: null,
    },
  },
  stt: {
    engine: 'whisper',
    fallback: 'parakeet',
    whisper_language: 'pl',
    use_vad: true,
    min_speech_ms: 250,
  },
  tts: {
    engine: 'supertonic',
    fallback: 'piper',
    default_voice: 'M1',
    lang: 'pl',
    steps: 5,
    speed: 1.05,
    default_format: 'wav',
    presets: {
      dziewczynka: { voice: 'F1', pitch: 1.22, speed: 1.08, gender: 'female', age: 'dziecko' },
      chlopiec: { voice: 'M1:0.4+F1:0.6', pitch: 1.18, speed: 1.08, gender: 'male', age: 'dziecko' },
      nastolatka: { voice: 'F2', pitch: 1.08, speed: 1.12, gender: 'female', age: 'nastolatek' },
      nastolatek: { voice: 'M1', pitch: 1.08, speed: 1.12, gender: 'male', age: 'nastolatek' },
      mloda_kobieta: { voice: 'F2', gender: 'female', age: '20-35' },
      mlody_mezczyzna: { voice: 'M1', gender: 'male', age: '20-35' },
      kobieta: { voice: 'F3', pitch: 0.98, gender: 'female', age: '35-55' },
      mezczyzna: { voice: 'M2', pitch: 0.97, gender: 'male', age: '35-55' },
      babcia: { voice: 'F4', pitch: 0.9, speed: 0.92, gender: 'female', age: '70+' },
      dziadek: { voice: 'M3', pitch: 0.86, speed: 0.9, gender: 'male', age: '70+' },
      grazyna: { voice: 'F3:0.6+F5:0.4', pitch: 0.95, speed: 1.12, gender: 'female', age: '50', description: 'zrzędliwa kontrolerka' },
      menel: { voice: 'M4', pitch: 0.82, speed: 0.95, gender: 'male', age: '50', description: 'zachrypnięty bywalec ławki' },
      kanar: { voice: 'M5', pitch: 0.92, speed: 1.05, gender: 'male', age: '40', description: 'służbowy, stanowczy' },
    },
  },
  llm: {
    ollama_url: 'http://127.0.0.1:11434',
    model: 'baytout3/gemma4-12b-qat-uncensored-hauhaucs-balanced:q4_k_m',
    allow_runtime_model_switch: false,
    think: false,
    num_ctx: 16384,
    temperature: 1.0,
    num_predict: 400,
  },
  memory: {
    chronicle_limit: 30,
    npc_history_limit: 12,
    turn_history_limit: 12,
    npc_auto_summary: true,
    npc_summary_batch: 6,
  },
  tunnel: {
    enabled: false,
  },
};

function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function deepMerge<T extends Record<string, unknown>>(base: T, over: Record<string, unknown>): T {
  const out: Record<string, unknown> = { ...base };
  for (const [k, v] of Object.entries(over)) {
    if (isRecord(v) && isRecord(out[k])) {
      out[k] = deepMerge(out[k] as Record<string, unknown>, v);
    } else if (v !== undefined) {
      out[k] = v;
    }
  }
  return out as T;
}

export function loadSettings(rootDir = process.cwd()): HubSettings {
  let merged = structuredClone(DEFAULT_SETTINGS) as unknown as Record<string, unknown>;
  for (const filename of ['config.yaml', 'config.local.yaml']) {
    const filePath = path.join(rootDir, filename);
    if (!fs.existsSync(filePath)) continue;
    try {
      const parsed = parseYaml(fs.readFileSync(filePath, 'utf-8'));
      if (isRecord(parsed)) {
        merged = deepMerge(merged, parsed);
      }
    } catch (err) {
      console.warn(`[config] Nie udało się wczytać ${filename}:`, err);
    }
  }
  const settings = merged as unknown as HubSettings;
  // Normalize preset ages to string (matching Pydantic coerce_numbers_to_str)
  for (const preset of Object.values(settings.tts.presets)) {
    if (preset.age !== undefined && preset.age !== null) {
      preset.age = String(preset.age);
    }
  }
  // Always honor container port/host overrides
  settings.server.host = process.env.HOST || '0.0.0.0';
  settings.server.port = Number(process.env.PORT || 3000);
  if (process.env.HUB_API_KEY) {
    settings.security.api_key = process.env.HUB_API_KEY;
  }
  if (process.env.HUB_ADMIN_KEY) {
    settings.security.admin.admin_key = process.env.HUB_ADMIN_KEY;
  }
  return settings;
}
