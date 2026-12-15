import http from 'node:http';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';
import express from 'express';
import { WebSocketServer, WebSocket } from 'ws';
import { loadSettings } from './src/config.ts';
import {
  checkApiKey,
  redactHealthForExternal,
  requireAdminMiddleware,
  requireApiKeyMiddleware,
  requireExternalDocsAccessMiddleware,
} from './src/security.ts';
import { MemoryStore } from './src/store.ts';
import { BASE_VOICES, VoiceNotFoundError, listVoicePresets, resolveVoice, synthesizeMockWav } from './src/audio.ts';
import {
  evaluateJudge,
  generateNpcResponse,
  speakerPrefix,
  splitSentences,
  type JudgeConfigInput,
  type TurnConfigInput,
} from './src/engine.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const settings = loadSettings(__dirname);
const store = new MemoryStore(
  settings.memory.chronicle_limit,
  settings.memory.npc_history_limit,
  settings.memory.turn_history_limit,
);
const startedAt = Date.now() / 1000;

export const MAX_AUDIO_BYTES = 25 * 1024 * 1024;
export const MAX_TTS_TEXT_CHARS = 4000;
export const MAX_USER_TEXT_CHARS = 8000;
export const MAX_SYSTEM_PROMPT_CHARS = 16000;
export const MAX_CHRONICLE_TEXT_CHARS = 2000;

function validateTurnLimits(cfg: TurnConfigInput, userText?: string): string | null {
  if (userText && userText.length > MAX_USER_TEXT_CHARS) {
    return `Pole user_text przekracza limit ${MAX_USER_TEXT_CHARS} znaków.`;
  }
  if (cfg.system_prompt && cfg.system_prompt.length > MAX_SYSTEM_PROMPT_CHARS) {
    return `Pole system_prompt przekracza limit ${MAX_SYSTEM_PROMPT_CHARS} znaków.`;
  }
  return null;
}

const app = express();
app.use(express.json({ limit: '4mb' }));

// CORS matching config.yaml
const corsRegex = settings.security.cors_origin_regex ? new RegExp(settings.security.cors_origin_regex) : null;
app.use((req, res, next) => {
  const origin = req.headers.origin;
  if (origin && (settings.security.cors_origins.includes(origin) || (corsRegex && corsRegex.test(origin)))) {
    res.setHeader('Access-Control-Allow-Origin', origin);
    res.setHeader('Vary', 'Origin');
  }
  res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS');
  res.setHeader('Access-Control-Allow-Headers', 'Content-Type, X-API-Key, X-Admin-Key');
  res.setHeader('Access-Control-Expose-Headers', 'X-TTS-ms, X-Sample-Rate, X-Voice-Id, X-Audio-Duration-ms');
  if (req.method === 'OPTIONS') {
    res.status(204).end();
    return;
  }
  next();
});

// ---------------- Static Playground & Docs ----------------
const playgroundPath = path.join(__dirname, 'public', 'playground.html');
const guardDocs = requireExternalDocsAccessMiddleware(settings);

app.get('/', guardDocs, (_req, res) => {
  res.sendFile(playgroundPath);
});

app.get('/playground', guardDocs, (_req, res) => {
  res.sendFile(playgroundPath);
});

app.get('/docs', guardDocs, (_req, res) => {
  res.type('text/html').send(`<!DOCTYPE html>
<html lang="pl">
<head>
  <meta charset="utf-8">
  <title>ai-game-hub · API Docs</title>
  <style>
    body { font: 14px/1.6 system-ui, sans-serif; background: #0b0d12; color: #e7eaf1; max-width: 860px; margin: 32px auto; padding: 0 20px; }
    h1, h2 { color: #fff; }
    code { background: #151922; padding: 2px 6px; border-radius: 5px; color: #b9c4ff; }
    .ep { background: #151922; border: 1px solid #242a37; border-radius: 10px; padding: 12px 16px; margin: 10px 0; }
    .m { font-weight: 700; color: #34d399; margin-right: 8px; }
    a { color: #6d8bff; }
  </style>
</head>
<body>
  <h1>ai-game-hub — API v1</h1>
  <p>Kontrakt REST + WebSocket (zobacz <code>API_CONTRACT.md</code> oraz <code>GAME_DEV_GUIDE.md</code>). <a href="/playground">← Powrót do Playground</a></p>
  <div class="ep"><span class="m">GET</span><code>/health</code> — status silników, głosy, pamięć, modele (okrojony bez klucza z zewnątrz)</div>
  <div class="ep"><span class="m">GET</span><code>/api/voices</code> — lista głosów i presetów postaci</div>
  <div class="ep"><span class="m">POST</span><code>/api/tts</code> — synteza mowy WAV (limit ${MAX_TTS_TEXT_CHARS} znaków)</div>
  <div class="ep"><span class="m">POST</span><code>/api/stt</code> — transkrypcja nagrania audio (limit 25 MB)</div>
  <div class="ep"><span class="m">POST</span><code>/api/npc/turn</code> — tura NPC (JSON Schema, state_fields, sędzia)</div>
  <div class="ep"><span class="m">GET / DELETE</span><code>/api/memory/:game_id/:session_id</code> — odczyt i czyszczenie pamięci</div>
  <div class="ep"><span class="m">POST</span><code>/api/memory/:game_id/:session_id/chronicle</code> — dopisanie wpisu do Kroniki</div>
  <div class="ep"><span class="m">PUT</span><code>/api/memory/:game_id/:session_id/npc/:npc_id</code> — podsumowanie i kontekst NPC</div>
  <div class="ep"><span class="m">PUT</span><code>/api/memory/:game_id/:session_id/npc/:npc_id/mood</code> — stan NPC wobec gracza</div>
  <div class="ep"><span class="m">GET / POST / PUT</span><code>/api/scores/:game_id/:session_id</code> — tablica wyników i gracze</div>
  <div class="ep"><span class="m">POST</span><code>/api/judge</code> — ocena punktowa na żądanie</div>
  <div class="ep"><span class="m">POST</span><code>/admin/shutdown</code> — zdalne wyłączenie (wyłączone domyślnie, wymaga X-Admin-Key)</div>
  <div class="ep"><span class="m">WS</span><code>/ws/text-turn</code> &amp; <code>/ws/voice-turn</code> — strumieniowe tury tekstowe i głosowe</div>
</body>
</html>`);
});

// ---------------- Health ----------------
app.get('/health', (req, res) => {
  const memUsage = process.memoryUsage();
  const totalRamMb = Math.round(os.totalmem() / 1_048_576);
  const freeRamMb = Math.round(os.freemem() / 1_048_576);
  const presets = listVoicePresets(settings);

  const fullHealth: Record<string, unknown> = {
    status: 'ok',
    uptime_s: Math.floor(Date.now() / 1000 - startedAt),
    engines: {
      stt: {
        ready: true,
        engine: 'whisper-large-v3 (preview stub)',
        vad: settings.stt.use_vad,
        fallback_uses: 0,
        load_ms: 15,
      },
      tts: {
        ready: true,
        engine: settings.tts.engine,
        fallback: null,
        default_voice: settings.tts.default_voice,
        load_ms: 10,
      },
      llm: {
        ready: true,
        warm: true,
        model: settings.llm.model,
        think_default: settings.llm.think,
        num_ctx: settings.llm.num_ctx,
        allow_runtime_model_switch: settings.llm.allow_runtime_model_switch,
        queue_waiting: 0,
        warmup_ms: 20,
      },
    },
    voices: BASE_VOICES,
    voice_presets: presets,
    models: {
      whisper: {
        key: 'whisper',
        label: 'Whisper / faster-whisper (STT)',
        path: 'in-memory preview adapter',
        ok: true,
        source: 'preview-stub',
        size_mb: 0,
        details: {},
        error: null,
      },
      supertonic: {
        key: 'supertonic',
        label: 'Supertonic 3 (TTS)',
        path: 'in-memory WAV preview adapter',
        ok: true,
        source: 'preview-stub',
        size_mb: 0,
        details: { voices: BASE_VOICES.map((v) => v.id) },
        error: null,
      },
    },
    ollama: {
      url: settings.llm.ollama_url,
      version: 'preview-adapter',
      reachable: true,
      models: [{ name: settings.llm.model, size_gb: 7.4 }],
      loaded: [{ name: settings.llm.model, size_gb: 7.4, vram_gb: 7.4, on_gpu_percent: 100, context: settings.llm.num_ctx }],
    },
    ollama_env: {
      OLLAMA_FLASH_ATTENTION: '1',
      OLLAMA_KV_CACHE_TYPE: 'q8_0',
      ok: true,
    },
    resources: {
      hub_ram_mb: Math.round(memUsage.rss / 1_048_576),
      system_ram_used_mb: totalRamMb - freeRamMb,
      system_ram_total_mb: totalRamMb,
      gpu: {
        name: 'Preview Runtime',
        vram_used_mb: 7400,
        vram_total_mb: 16384,
        vram_free_mb: 8984,
      },
    },
    tunnel: { enabled: false, url: null, error: null },
    errors: {},
  };

  const queryKey = typeof req.query.api_key === 'string' ? req.query.api_key : undefined;
  res.json(redactHealthForExternal(fullHealth, settings, req.socket.remoteAddress, req.headers, queryKey));
});

// ---------------- Protected API router ----------------
const api = express.Router();
api.use(requireApiKeyMiddleware(settings));

api.get('/voices', (_req, res) => {
  res.json({
    voices: BASE_VOICES,
    presets: listVoicePresets(settings),
    default_voice: settings.tts.default_voice,
    syntax: { blend: 'F2:0.7+F4:0.3', piper: 'piper:gosia', pitch_range: [0.7, 1.4] },
  });
});

api.post('/stt', express.raw({ type: '*/*', limit: MAX_AUDIO_BYTES }), (req, res) => {
  const t0 = performance.now();
  const body = Buffer.isBuffer(req.body) ? req.body : Buffer.alloc(0);
  if (body.length > MAX_AUDIO_BYTES) {
    res.status(413).json({ detail: 'Nagranie przekracza limit 25 MB.' });
    return;
  }
  if (body.length < 100) {
    res.status(422).json({
      error: 'empty_audio',
      message: 'Nie wykryto mowy (cisza lub zbyt krótkie nagranie).',
      ms: Math.round(performance.now() - t0),
    });
    return;
  }
  const approxSec = Number(Math.max(0.5, body.length / 16000).toFixed(2));
  res.json({
    text: 'Dzień dobry, chciałbym wejść do środka — mam świetny humor i pomysł na imprezę!',
    ms: Math.max(8, Math.round(performance.now() - t0)),
    audio_s: approxSec,
    engine: settings.stt.engine,
  });
});

api.post('/tts', (req, res) => {
  const t0 = performance.now();
  const { text = '', voice_id, pitch, speed } = req.body ?? {};
  const strText = String(text);
  if (strText.length > MAX_TTS_TEXT_CHARS) {
    res.status(400).json({ detail: `Tekst do syntezy przekracza limit ${MAX_TTS_TEXT_CHARS} znaków.` });
    return;
  }
  try {
    const voice = resolveVoice(settings, voice_id, pitch, speed);
    const { wav, sampleRate, durationMs } = synthesizeMockWav(strText, voice);
    res
      .status(200)
      .set({
        'Content-Type': 'audio/wav',
        'X-TTS-ms': String(Math.max(5, Math.round(performance.now() - t0))),
        'X-Sample-Rate': String(sampleRate),
        'X-Voice-Id': voice.name,
        'X-Audio-Duration-ms': String(durationMs),
      })
      .send(wav);
  } catch (err) {
    if (err instanceof VoiceNotFoundError) {
      res.status(400).json({ detail: err.message });
      return;
    }
    res.status(500).json({ detail: err instanceof Error ? err.message : 'Błąd TTS' });
  }
});

api.post('/npc/turn', async (req, res) => {
  const t0 = performance.now();
  const cfg = (req.body ?? {}) as TurnConfigInput;
  if (!cfg.user_text || !cfg.user_text.trim()) {
    res.status(400).json({ detail: 'Pole user_text jest wymagane.' });
    return;
  }
  const limitErr = validateTurnLimits(cfg, cfg.user_text);
  if (limitErr) {
    res.status(400).json({ detail: limitErr });
    return;
  }
  try {
    const out = await store.withWriteLock(() => executeTurnSync(cfg, cfg.user_text!.trim(), t0));
    const response: Record<string, unknown> = { ...out.result };
    delete response.event;
    response.total_ms = out.total_ms;
    if (out.judge) {
      const { event: _ev, ...judgeClean } = out.judge;
      response.judge = judgeClean;
    }
    if (cfg.voice_id && cfg.tts !== false && out.result.text) {
      const voice = resolveVoice(settings, cfg.voice_id, cfg.pitch, cfg.speed);
      const { wav } = synthesizeMockWav(String(out.result.text), voice);
      response.audio_b64 = wav.toString('base64');
      response.audio_format = 'wav';
      response.first_audio_ms = Math.max(15, Math.round(performance.now() - t0));
    }
    res.json(response);
  } catch (err) {
    res.status(400).json({ detail: err instanceof Error ? err.message : String(err) });
  }
});

api.get('/memory/:gameId/:sessionId', (req, res) => {
  res.json(store.dump(req.params.gameId, req.params.sessionId));
});

api.delete('/memory/:gameId/:sessionId', async (req, res) => {
  const npcId = typeof req.query.npc_id === 'string' ? req.query.npc_id : null;
  const turnId = typeof req.query.turn_id === 'string' ? req.query.turn_id : null;
  const deleted = await store.withWriteLock(() => store.reset(req.params.gameId, req.params.sessionId, npcId, turnId));
  res.json({ deleted });
});

api.post('/memory/:gameId/:sessionId/chronicle', async (req, res) => {
  const { text = '', source = 'game', npc_id = null, turn_id = null } = req.body ?? {};
  const trimmed = String(text).trim();
  if (!trimmed) {
    res.status(400).json({ detail: 'Pusty wpis kroniki.' });
    return;
  }
  if (trimmed.length > MAX_CHRONICLE_TEXT_CHARS) {
    res.status(400).json({ detail: `Wpis kroniki przekracza limit ${MAX_CHRONICLE_TEXT_CHARS} znaków.` });
    return;
  }
  const id = await store.withWriteLock(() =>
    store.addChronicle(req.params.gameId, req.params.sessionId, trimmed, source, npc_id, turn_id),
  );
  res.json({ id });
});

api.put('/memory/:gameId/:sessionId/npc/:npcId', async (req, res) => {
  const { summary, world_context } = req.body ?? {};
  const state = await store.withWriteLock(() =>
    store.setNpcState(req.params.gameId, req.params.sessionId, req.params.npcId, summary, world_context),
  );
  res.json(state);
});

api.put('/memory/:gameId/:sessionId/npc/:npcId/mood', async (req, res) => {
  const playerId = typeof req.query.player_id === 'string' ? req.query.player_id : '';
  const { values = {}, replace = false } = req.body ?? {};
  const mood = await store.withWriteLock(() =>
    store.setMood(req.params.gameId, req.params.sessionId, req.params.npcId, playerId, values, Boolean(replace)),
  );
  res.json(mood);
});

api.get('/scores/:gameId/:sessionId', (req, res) => {
  const historyLimit = Number(req.query.history || 50);
  res.json({
    players: store.getPlayers(req.params.gameId, req.params.sessionId),
    history: store.scoreHistory(req.params.gameId, req.params.sessionId, historyLimit),
  });
});

api.post('/scores/:gameId/:sessionId', async (req, res) => {
  const { changes = [], npc_id = null, turn_id = null } = req.body ?? {};
  const payload = await store.withWriteLock(() => {
    const applied = store.applyScoreChanges(req.params.gameId, req.params.sessionId, changes, 'game', npc_id, turn_id);
    return {
      changes: applied,
      players: store.getPlayers(req.params.gameId, req.params.sessionId),
    };
  });
  res.json(payload);
});

api.put('/scores/:gameId/:sessionId/:playerId', async (req, res) => {
  const { name, score, reason } = req.body ?? {};
  const player = await store.withWriteLock(() =>
    store.setPlayer(req.params.gameId, req.params.sessionId, req.params.playerId, score, name, reason),
  );
  res.json(player);
});

api.post('/judge', async (req, res) => {
  const body = (req.body ?? {}) as JudgeConfigInput & {
    game_id?: string;
    session_id?: string;
    npc_id?: string | null;
    turn_id?: string | null;
    memory_mode?: 'session_chronicle' | 'npc_private' | 'none';
    transcript?: string | null;
  };
  try {
    const out = await store.withWriteLock(() =>
      evaluateJudge({
        store,
        cfg: { ...body, scope: body.scope ?? 'dialog' },
        gameId: body.game_id || 'default',
        sessionId: body.session_id || 'default',
        npcId: body.npc_id ?? null,
        turnId: body.turn_id ?? null,
        memoryMode: body.memory_mode || 'session_chronicle',
        transcript: body.transcript ?? null,
      }),
    );
    const { event: _ev, ...rest } = out;
    res.json(rest);
  } catch (err) {
    res.status(400).json({ detail: err instanceof Error ? err.message : String(err) });
  }
});

app.use('/api', api);

app.post('/admin/shutdown', requireAdminMiddleware(settings), (_req, res) => {
  res.json({ ok: true, message: 'Hub zostanie zamknięty.' });
  setTimeout(() => process.exit(0), 300);
});

// Payload-too-large friendly JSON handler
app.use((err: unknown, _req: express.Request, res: express.Response, next: express.NextFunction) => {
  if (err && typeof err === 'object' && 'type' in err && (err as { type?: string }).type === 'entity.too.large') {
    res.status(413).json({ detail: 'Żądanie przekracza dozwolony limit rozmiaru.' });
    return;
  }
  next(err);
});

// ---------------- Turn helper ----------------
function executeTurnSync(cfg: TurnConfigInput, userText: string, t0: number) {
  const gameId = cfg.game_id || 'default';
  const sessionId = cfg.session_id || 'default';
  const mode = cfg.memory_mode || 'session_chronicle';
  const spoken = speakerPrefix(cfg.player_id, cfg.player_name) + userText;

  if (cfg.player_id) {
    store.ensurePlayer(gameId, sessionId, cfg.player_id, cfg.player_name);
  }
  if (cfg.voice_id && cfg.tts !== false) {
    resolveVoice(settings, cfg.voice_id, cfg.pitch, cfg.speed);
  }

  store.buildMessages({
    mode,
    gameId,
    sessionId,
    systemPrompt: cfg.system_prompt || '',
    userText: spoken,
    npcId: cfg.npc_id,
    turnId: cfg.turn_id,
    worldContext: cfg.world_context,
  });

  const moodBefore =
    cfg.state_fields?.length && cfg.npc_id
      ? store.getMood(gameId, sessionId, cfg.npc_id, cfg.player_id || '')
      : {};
  const history =
    mode === 'npc_private' && cfg.npc_id
      ? store.getHistory(gameId, sessionId, 'npc', cfg.npc_id, store.npcHistoryLimit)
      : cfg.turn_id
        ? store.getHistory(gameId, sessionId, 'turn', cfg.turn_id, store.turnHistoryLimit)
        : [];
  const chronicle = store.getChronicle(gameId, sessionId);

  const gen = generateNpcResponse({ cfg, userText, moodBefore, history, chronicle });

  let chronicleId: number | null = null;
  if (cfg.save_memory !== false) {
    const noteField = cfg.chronicle_field || 'notatka_do_kroniki';
    const noteVal = gen.jsonData && typeof gen.jsonData[noteField] === 'string' ? String(gen.jsonData[noteField]) : null;
    chronicleId = store.saveTurn({
      mode,
      gameId,
      sessionId,
      npcId: cfg.npc_id,
      turnId: cfg.turn_id,
      userText: spoken,
      assistantRaw: gen.raw,
      chronicleNote: noteVal,
    });
  }

  let moodAfter: Record<string, unknown> | null = null;
  if (cfg.state_fields?.length && cfg.npc_id && gen.newMood) {
    moodAfter =
      cfg.save_memory !== false
        ? store.setMood(gameId, sessionId, cfg.npc_id, cfg.player_id || '', gen.newMood)
        : { ...moodBefore, ...gen.newMood };
  }

  const llmMs = Math.max(18, Math.round(performance.now() - t0));
  const result = {
    event: 'llm_result',
    text: gen.speechText,
    json_data: gen.jsonData,
    raw: cfg.json_schema ? gen.raw : null,
    speech_field: gen.speechField,
    thinking: gen.thinking,
    llm_ms: llmMs,
    first_token_ms: Math.min(llmMs, 24),
    tokens_per_s: 76.2,
    output_tokens: Math.max(12, Math.round(gen.raw.length / 4)),
    prompt_tokens: 185,
    chronicle_id: chronicleId,
    at_ms: Math.max(20, Math.round(performance.now() - t0)),
    npc_state: moodAfter,
    npc_state_prev: Object.keys(moodBefore).length ? moodBefore : null,
  };

  let judgeResult = null;
  if (cfg.judge) {
    judgeResult = evaluateJudge({
      store,
      cfg: cfg.judge,
      gameId,
      sessionId,
      npcId: cfg.npc_id,
      turnId: cfg.turn_id,
      memoryMode: mode,
      currentPlayer: cfg.player_id,
      currentPlayerName: cfg.player_name,
      exchange: [spoken, gen.speechText || gen.raw],
    });
  }

  return {
    result,
    judge: judgeResult,
    spoken,
    total_ms: Math.max(25, Math.round(performance.now() - t0)),
  };
}

// ---------------- HTTP + WebSocket Server ----------------
const server = http.createServer(app);
const wss = new WebSocketServer({ noServer: true, maxPayload: 32 * 1024 * 1024 });

server.on('upgrade', (request, socket, head) => {
  const url = new URL(request.url || '/', `http://${request.headers.host || 'localhost'}`);
  if (url.pathname !== '/ws/text-turn' && url.pathname !== '/ws/voice-turn') {
    socket.destroy();
    return;
  }
  wss.handleUpgrade(request, socket, head, (ws) => {
    const authErr = checkApiKey(
      settings,
      request.socket.remoteAddress,
      request.headers,
      url.searchParams.get('api_key') ?? undefined,
      true,
    );
    if (authErr) {
      ws.send(JSON.stringify({ event: 'error', code: 'unauthorized', message: authErr.message }));
      ws.close(4401);
      return;
    }
    if (url.pathname === '/ws/text-turn') {
      handleTextTurnWs(ws);
    } else {
      handleVoiceTurnWs(ws);
    }
  });
});

function sendJson(ws: WebSocket, payload: Record<string, unknown>): void {
  if (ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

async function streamTurnOverWs(
  ws: WebSocket,
  cfg: TurnConfigInput,
  userText: string,
  t0: number,
  isAborted: () => boolean,
): Promise<void> {
  const limitErr = validateTurnLimits(cfg, userText);
  if (limitErr) {
    sendJson(ws, { event: 'error', code: 'bad_request', message: limitErr });
    return;
  }
  try {
    const out = await store.withWriteLock(() => executeTurnSync(cfg, userText, t0));

    if (out.result.thinking && cfg.stream_thinking) {
      sendJson(ws, { event: 'llm_thinking', text: out.result.thinking });
    }

    if (cfg.stream_tokens && !cfg.json_schema) {
      const words = out.result.text.split(/(\s+)/);
      for (const word of words) {
        if (isAborted() || ws.readyState !== WebSocket.OPEN) {
          sendJson(ws, { event: 'aborted' });
          return;
        }
        sendJson(ws, { event: 'llm_token', text: word });
        await delay(12);
      }
    }

    if (isAborted()) {
      sendJson(ws, { event: 'aborted' });
      return;
    }

    sendJson(ws, out.result);

    if (cfg.tts !== false && out.result.text) {
      const voice = resolveVoice(settings, cfg.voice_id, cfg.pitch, cfg.speed);
      const sentences = splitSentences(out.result.text);
      let firstAudioMs: number | null = null;
      let totalBytes = 0;
      let ttsMsSum = 0;

      for (let seq = 0; seq < sentences.length; seq++) {
        if (isAborted() || ws.readyState !== WebSocket.OPEN) {
          sendJson(ws, { event: 'aborted' });
          return;
        }
        const st = performance.now();
        const { wav, sampleRate, durationMs } = synthesizeMockWav(sentences[seq], voice);
        const synthMs = Math.max(4, Math.round(performance.now() - st));
        const atMs = Math.max(25, Math.round(performance.now() - t0));
        if (firstAudioMs === null) firstAudioMs = atMs;
        ttsMsSum += synthMs;
        totalBytes += wav.length;

        sendJson(ws, {
          event: 'audio',
          seq,
          text: sentences[seq],
          format: 'wav',
          sample_rate: sampleRate,
          bytes: wav.length,
          duration_ms: durationMs,
          synth_ms: synthMs,
          at_ms: atMs,
        });
        if (ws.readyState === WebSocket.OPEN) {
          ws.send(wav);
        }
      }

      sendJson(ws, {
        event: 'tts_done',
        first_audio_ms: firstAudioMs,
        total_ms: Math.max(30, Math.round(performance.now() - t0)),
        chunks: sentences.length,
        tts_ms_sum: ttsMsSum,
        audio_bytes: totalBytes,
        format: 'wav',
        voice_id: voice.name,
      });
    }

    if (out.judge) {
      if (isAborted()) {
        sendJson(ws, { event: 'aborted' });
        return;
      }
      sendJson(ws, {
        event: 'judging',
        scope: cfg.judge?.scope || 'turn',
        players: cfg.judge?.players || [],
      });
      await delay(220);
      if (isAborted()) {
        sendJson(ws, { event: 'aborted' });
        return;
      }
      sendJson(ws, { ...out.judge, at_ms: Math.round(performance.now() - t0) });
    }
  } catch (err) {
    const code = err instanceof VoiceNotFoundError ? 'bad_voice' : 'bad_request';
    sendJson(ws, { event: 'error', code, message: err instanceof Error ? err.message : String(err) });
  }
}

async function runJudgeOverWs(ws: WebSocket, msg: Record<string, unknown>, isAborted: () => boolean): Promise<void> {
  try {
    const gameId = String(msg.game_id || 'default');
    const sessionId = String(msg.session_id || 'default');
    const cfg = msg as unknown as JudgeConfigInput & {
      npc_id?: string | null;
      turn_id?: string | null;
      memory_mode?: 'session_chronicle' | 'npc_private' | 'none';
      transcript?: string | null;
    };
    sendJson(ws, {
      event: 'judging',
      scope: cfg.transcript ? 'transcript' : cfg.scope || 'dialog',
      players: cfg.players || [],
    });
    await delay(220);
    if (isAborted()) {
      sendJson(ws, { event: 'aborted' });
      return;
    }
    const out = await store.withWriteLock(() =>
      evaluateJudge({
        store,
        cfg: { ...cfg, scope: cfg.scope ?? 'dialog' },
        gameId,
        sessionId,
        npcId: cfg.npc_id ?? null,
        turnId: cfg.turn_id ?? null,
        memoryMode: cfg.memory_mode || 'session_chronicle',
        transcript: cfg.transcript ?? null,
      }),
    );
    sendJson(ws, out);
  } catch (err) {
    sendJson(ws, { event: 'error', code: 'judge_error', message: err instanceof Error ? err.message : String(err) });
  }
}

function handleTextTurnWs(ws: WebSocket): void {
  let aborted = false;
  let queue: Promise<void> = Promise.resolve();

  ws.on('message', (raw, isBinary) => {
    if (isBinary) {
      sendJson(ws, { event: 'error', code: 'bad_request', message: 'Oczekiwano wiadomości JSON.' });
      return;
    }
    let msg: Record<string, unknown>;
    try {
      msg = JSON.parse(raw.toString('utf-8')) as Record<string, unknown>;
    } catch {
      sendJson(ws, { event: 'error', code: 'bad_request', message: 'Niepoprawny JSON.' });
      return;
    }
    if (msg.type === 'ping') {
      sendJson(ws, { event: 'pong' });
      return;
    }
    if (msg.type === 'abort') {
      aborted = true;
      sendJson(ws, { event: 'aborted' });
      return;
    }

    // Serialize turns and judge invocations in strict FIFO order
    queue = queue.then(async () => {
      if (ws.readyState !== WebSocket.OPEN) return;
      if (msg.type === 'judge') {
        aborted = false;
        await runJudgeOverWs(ws, msg, () => aborted);
        return;
      }
      if (msg.type !== 'start') {
        sendJson(ws, { event: 'error', code: 'bad_request', message: 'Oczekiwano {"type": "start", "user_text": ...}.' });
        return;
      }
      const cfg = msg as unknown as TurnConfigInput;
      if (!cfg.user_text || !cfg.user_text.trim()) {
        sendJson(ws, { event: 'error', code: 'bad_request', message: 'Pole user_text jest wymagane.' });
        return;
      }
      aborted = false;
      const t0 = performance.now();
      sendJson(ws, { event: 'started' });
      await streamTurnOverWs(ws, cfg, cfg.user_text.trim(), t0, () => aborted);
    });
  });
}

function handleVoiceTurnWs(ws: WebSocket): void {
  let activeCfg: TurnConfigInput | null = null;
  let audioChunks: Buffer[] = [];
  let totalAudioBytes = 0;
  let awaitingDecision: { cfg: TurnConfigInput; text: string; t0: number } | null = null;
  let aborted = false;
  let queue: Promise<void> = Promise.resolve();

  ws.on('message', (raw, isBinary) => {
    if (isBinary) {
      if (!activeCfg) {
        sendJson(ws, { event: 'error', code: 'bad_request', message: 'Audio bez aktywnej tury - najpierw wyślij start.' });
        return;
      }
      const buf = Buffer.isBuffer(raw) ? raw : Buffer.from(raw as ArrayBuffer);
      totalAudioBytes += buf.length;
      if (totalAudioBytes > MAX_AUDIO_BYTES) {
        activeCfg = null;
        audioChunks = [];
        totalAudioBytes = 0;
        sendJson(ws, { event: 'error', code: 'audio_too_large', message: 'Nagranie przekracza 25 MB.' });
        return;
      }
      audioChunks.push(buf);
      return;
    }

    let msg: Record<string, unknown>;
    try {
      msg = JSON.parse(raw.toString('utf-8')) as Record<string, unknown>;
    } catch {
      sendJson(ws, { event: 'error', code: 'bad_request', message: 'Niepoprawny JSON.' });
      return;
    }

    if (msg.type === 'ping') {
      sendJson(ws, { event: 'pong' });
      return;
    }
    if (msg.type === 'abort') {
      aborted = true;
      activeCfg = null;
      awaitingDecision = null;
      audioChunks = [];
      totalAudioBytes = 0;
      sendJson(ws, { event: 'aborted' });
      return;
    }

    queue = queue.then(async () => {
      if (ws.readyState !== WebSocket.OPEN) return;
      if (msg.type === 'judge') {
        aborted = false;
        await runJudgeOverWs(ws, msg, () => aborted);
        return;
      }
      if (msg.type === 'start') {
        activeCfg = msg as unknown as TurnConfigInput;
        audioChunks = [];
        totalAudioBytes = 0;
        awaitingDecision = null;
        aborted = false;
        sendJson(ws, { event: 'started' });
        return;
      }
      if (msg.type === 'continue' && awaitingDecision) {
        const pending = awaitingDecision;
        awaitingDecision = null;
        const finalText = typeof msg.user_text === 'string' && msg.user_text.trim() ? msg.user_text.trim() : pending.text;
        await streamTurnOverWs(ws, pending.cfg, finalText, pending.t0, () => aborted);
        return;
      }
      if (msg.type === 'end') {
        if (!activeCfg) {
          sendJson(ws, { event: 'error', code: 'bad_request', message: 'Brak aktywnej tury (start).' });
          return;
        }
        const cfg = activeCfg;
        const blob = Buffer.concat(audioChunks);
        activeCfg = null;
        audioChunks = [];
        totalAudioBytes = 0;

        const t0 = performance.now();
        if (blob.length < 100) {
          sendJson(ws, {
            event: 'error',
            code: 'empty_audio',
            message: 'Nie wykryto mowy (cisza lub zbyt krótkie nagranie).',
            stt_ms: Math.round(performance.now() - t0),
          });
          return;
        }

        const transcript = 'Dzień dobry, mam świetny pomysł i chcę wejść na imprezę!';
        sendJson(ws, {
          event: 'transcript',
          text: transcript,
          stt_ms: Math.max(12, Math.round(performance.now() - t0)),
          audio_s: Number(Math.max(0.5, blob.length / 16000).toFixed(2)),
        });

        if (cfg.pause_after_transcript) {
          awaitingDecision = { cfg, text: transcript, t0 };
          sendJson(ws, {
            event: 'awaiting_decision',
            hint: 'Wyślij {"type":"continue"} (opcjonalnie z user_text) albo {"type":"abort"}.',
          });
          return;
        }
        await streamTurnOverWs(ws, cfg, transcript, t0, () => aborted);
        return;
      }

      sendJson(ws, { event: 'error', code: 'bad_request', message: `Nieznany typ wiadomości: ${String(msg.type)}` });
    });
  });
}

server.listen(settings.server.port, settings.server.host, () => {
  console.log(`[ai-game-hub] Listening on http://${settings.server.host}:${settings.server.port}`);
});
