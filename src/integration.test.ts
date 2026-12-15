import test from 'node:test';
import assert from 'node:assert/strict';
import WebSocket from 'ws';
import type { Request, Response } from 'express';
import { loadSettings } from './config.ts';
import { requireExternalDocsAccessMiddleware, requireAdminMiddleware } from './security.ts';

const HUB_URL = (process.env.HUB_URL || 'http://127.0.0.1:3000').replace(/\/$/, '');
const WS_URL = HUB_URL.replace(/^http/, 'ws');

type WsFrame =
  | { kind: 'json'; data: Record<string, unknown> }
  | { kind: 'binary'; data: Buffer };

function connectWs(pathWithQuery: string): Promise<WebSocket> {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(`${WS_URL}${pathWithQuery}`);
    ws.once('open', () => resolve(ws));
    ws.once('error', reject);
  });
}

function collectUntil(
  ws: WebSocket,
  predicate: (frames: WsFrame[]) => boolean,
  timeoutMs = 8000,
): Promise<WsFrame[]> {
  return new Promise((resolve, reject) => {
    const frames: WsFrame[] = [];
    const timer = setTimeout(() => {
      cleanup();
      reject(new Error(`Timeout waiting for WS condition; got ${frames.length} frames`));
    }, timeoutMs);

    const onMessage = (raw: WebSocket.RawData, isBinary: boolean) => {
      if (isBinary) {
        frames.push({ kind: 'binary', data: Buffer.isBuffer(raw) ? raw : Buffer.from(raw as ArrayBuffer) });
      } else {
        frames.push({ kind: 'json', data: JSON.parse(raw.toString('utf-8')) as Record<string, unknown> });
      }
      if (predicate(frames)) {
        cleanup();
        resolve(frames);
      }
    };
    const onError = (err: Error) => {
      cleanup();
      reject(err);
    };
    const cleanup = () => {
      clearTimeout(timer);
      ws.off('message', onMessage);
      ws.off('error', onError);
    };

    ws.on('message', onMessage);
    ws.on('error', onError);
  });
}

test('GET /health, /api/voices, /playground, /docs respond cleanly', async () => {
  const healthRes = await fetch(`${HUB_URL}/health`);
  assert.equal(healthRes.status, 200);
  const health = (await healthRes.json()) as Record<string, unknown>;
  assert.equal(health.status, 'ok');
  assert.ok(Array.isArray(health.voices));
  assert.ok(Array.isArray(health.voice_presets));

  const voicesRes = await fetch(`${HUB_URL}/api/voices`);
  assert.equal(voicesRes.status, 200);
  const voices = (await voicesRes.json()) as { voices: unknown[]; presets: unknown[] };
  assert.equal(voices.voices.length, 10);
  assert.ok(voices.presets.length >= 10);

  const pgRes = await fetch(`${HUB_URL}/playground`);
  assert.equal(pgRes.status, 200);
  const pgHtml = await pgRes.text();
  assert.ok(pgHtml.includes('ai-game-hub'));

  const docsRes = await fetch(`${HUB_URL}/docs`);
  assert.equal(docsRes.status, 200);
  const docsHtml = await docsRes.text();
  assert.ok(docsHtml.includes('/api/npc/turn'));
});

test('POST /api/tts and /api/stt enforce valid responses and input limits', async () => {
  const ttsOk = await fetch(`${HUB_URL}/api/tts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text: 'Bilet do kontroli!', voice_id: 'kanar' }),
  });
  assert.equal(ttsOk.status, 200);
  assert.equal(ttsOk.headers.get('content-type'), 'audio/wav');
  const wav = Buffer.from(await ttsOk.arrayBuffer());
  assert.equal(wav.subarray(0, 4).toString('ascii'), 'RIFF');

  const ttsBadVoice = await fetch(`${HUB_URL}/api/tts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text: 'Test', voice_id: 'NIEISTNIEJE99' }),
  });
  assert.equal(ttsBadVoice.status, 400);

  const ttsTooLong = await fetch(`${HUB_URL}/api/tts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text: 'A'.repeat(4001), voice_id: 'M1' }),
  });
  assert.equal(ttsTooLong.status, 400);

  const sttEmpty = await fetch(`${HUB_URL}/api/stt`, {
    method: 'POST',
    headers: { 'Content-Type': 'audio/wav' },
    body: Buffer.alloc(12),
  });
  assert.equal(sttEmpty.status, 422);

  const sttOk = await fetch(`${HUB_URL}/api/stt`, {
    method: 'POST',
    headers: { 'Content-Type': 'audio/wav' },
    body: wav,
  });
  assert.equal(sttOk.status, 200);
  const sttJson = (await sttOk.json()) as { text: string };
  assert.ok(sttJson.text.length > 0);
});

test('REST /api/npc/turn, memory isolation, moods, scores, judge, and limits work end-to-end', async () => {
  const gameId = 'int-test';
  const sessionId = `sess-${Date.now()}`;

  try {
    // Reject oversized user_text and system_prompt
    const bigUser = await fetch(`${HUB_URL}/api/npc/turn`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ game_id: gameId, session_id: sessionId, user_text: 'x'.repeat(8001) }),
    });
    assert.equal(bigUser.status, 400);

    const bigPrompt = await fetch(`${HUB_URL}/api/npc/turn`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        game_id: gameId,
        session_id: sessionId,
        user_text: 'Hej',
        system_prompt: 'p'.repeat(16001),
      }),
    });
    assert.equal(bigPrompt.status, 400);

    // Reject oversized chronicle entry
    const bigChron = await fetch(`${HUB_URL}/api/memory/${gameId}/${sessionId}/chronicle`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: 'k'.repeat(2001) }),
    });
    assert.equal(bigChron.status, 400);

    // Add valid chronicle entry
    const chronOk = await fetch(`${HUB_URL}/api/memory/${gameId}/${sessionId}/chronicle`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: 'Smok przeleciał nad rynkiem.' }),
    });
    assert.equal(chronOk.status, 200);

    // Register players
    const p1Res = await fetch(`${HUB_URL}/api/scores/${gameId}/${sessionId}/p1`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: 'Ania', score: 0 }),
    });
    assert.equal(p1Res.status, 200);

    // Run NPC turn with JSON schema, state_fields, voice, and judge
    const turnRes = await fetch(`${HUB_URL}/api/npc/turn`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        game_id: gameId,
        session_id: sessionId,
        turn_id: 't1',
        npc_id: 'zenon',
        player_id: 'p1',
        player_name: 'Ania',
        user_text: 'Przyprowadziłam saksofonistę i pizzę na imprezę!',
        voice_id: 'kanar',
        state_fields: ['zlosc'],
        json_schema: {
          type: 'object',
          properties: {
            reakcja_npc: { type: 'string' },
            zlosc: { type: 'integer', minimum: 0, maximum: 10 },
            notatka_do_kroniki: { type: 'string' },
          },
          required: ['reakcja_npc', 'zlosc', 'notatka_do_kroniki'],
        },
        judge: {
          rules: 'Nagradzaj oryginalność i humor.',
          players: ['p1'],
          min_delta: -3,
          max_delta: 3,
        },
      }),
    });
    assert.equal(turnRes.status, 200);
    const turn = (await turnRes.json()) as Record<string, unknown>;
    assert.ok(typeof turn.text === 'string' && turn.text.length > 0);
    assert.ok(typeof turn.audio_b64 === 'string' && turn.audio_b64.length > 40);
    assert.ok(turn.json_data && typeof turn.json_data === 'object');
    assert.ok(turn.judge && typeof turn.judge === 'object');

    // Verify memory & score persisted
    const memRes = await fetch(`${HUB_URL}/api/memory/${gameId}/${sessionId}`);
    assert.equal(memRes.status, 200);
    const mem = (await memRes.json()) as { chronicle: unknown[]; moods: Record<string, unknown> };
    assert.ok(mem.chronicle.length >= 1);
    assert.ok(Object.keys(mem.moods).length >= 1);

    const scoresRes = await fetch(`${HUB_URL}/api/scores/${gameId}/${sessionId}`);
    assert.equal(scoresRes.status, 200);
    const scores = (await scoresRes.json()) as { players: Array<{ player_id: string; score: number }> };
    assert.ok(scores.players.some((p) => p.player_id === 'p1' && p.score > 0));
  } finally {
    await fetch(`${HUB_URL}/api/memory/${gameId}/${sessionId}`, { method: 'DELETE' });
  }
});

test('WS /ws/text-turn streams tokens, audio binary WAV, judge, and preserves FIFO order', async () => {
  const gameId = 'ws-text-test';
  const sessionId = `ws-s-${Date.now()}`;
  const ws = await connectWs('/ws/text-turn');

  try {
    // Ping / pong
    const pongPromise = collectUntil(ws, (f) => f.some((x) => x.kind === 'json' && x.data.event === 'pong'));
    ws.send(JSON.stringify({ type: 'ping' }));
    const pongFrames = await pongPromise;
    assert.ok(pongFrames.some((x) => x.kind === 'json' && x.data.event === 'pong'));

    // Two back-to-back turns must complete sequentially (FIFO: 2 started + 2 tts_done)
    const turnsPromise = collectUntil(
      ws,
      (f) => f.filter((x) => x.kind === 'json' && x.data.event === 'tts_done').length === 2,
      10000,
    );
    ws.send(
      JSON.stringify({
        type: 'start',
        game_id: gameId,
        session_id: sessionId,
        turn_id: 't1',
        npc_id: 'piekarz',
        voice_id: 'M4',
        stream_tokens: true,
        user_text: 'Dzień dobry, poproszę bochenek chleba.',
      }),
    );
    ws.send(
      JSON.stringify({
        type: 'start',
        game_id: gameId,
        session_id: sessionId,
        turn_id: 't1',
        npc_id: 'piekarz',
        voice_id: 'M4',
        user_text: 'A macie może świeże drożdżówki?',
      }),
    );

    const frames = await turnsPromise;
    const events = frames.filter((f) => f.kind === 'json').map((f) => (f.data as Record<string, unknown>).event);
    const binaries = frames.filter((f) => f.kind === 'binary');
    assert.ok(binaries.length >= 2, 'Expected binary WAV chunks');
    assert.equal((binaries[0].data as Buffer).subarray(0, 4).toString('ascii'), 'RIFF');

    // FIFO check: first tts_done happens before second started
    const firstDoneIdx = events.indexOf('tts_done');
    const secondStartedIdx = events.indexOf('started', 1);
    assert.ok(firstDoneIdx > 0 && secondStartedIdx > firstDoneIdx, `Expected strict FIFO order, got: ${events.join(', ')}`);
  } finally {
    ws.close();
    await fetch(`${HUB_URL}/api/memory/${gameId}/${sessionId}`, { method: 'DELETE' });
  }
});

test('WS /ws/voice-turn supports pause_after_transcript with both abort and continue', async () => {
  const gameId = 'ws-voice-test';
  const sessionId = `ws-v-${Date.now()}`;
  const ws = await connectWs('/ws/voice-turn');
  const fakeAudio = Buffer.alloc(4096, 1);

  try {
    // Flow 1: pause_after_transcript -> abort (forbidden word detected by game)
    const waitDecision = collectUntil(ws, (f) => f.some((x) => x.kind === 'json' && x.data.event === 'awaiting_decision'));
    ws.send(
      JSON.stringify({
        type: 'start',
        game_id: gameId,
        session_id: sessionId,
        turn_id: 'v1',
        npc_id: 'zenon',
        pause_after_transcript: true,
      }),
    );
    ws.send(fakeAudio);
    ws.send(JSON.stringify({ type: 'end' }));
    const decisionFrames = await waitDecision;
    assert.ok(decisionFrames.some((x) => x.kind === 'json' && x.data.event === 'transcript'));

    const waitAborted = collectUntil(ws, (f) => f.some((x) => x.kind === 'json' && x.data.event === 'aborted'));
    ws.send(JSON.stringify({ type: 'abort' }));
    await waitAborted;

    // Flow 2: pause_after_transcript -> continue -> audio + tts_done
    const waitDecision2 = collectUntil(ws, (f) => f.some((x) => x.kind === 'json' && x.data.event === 'awaiting_decision'));
    ws.send(
      JSON.stringify({
        type: 'start',
        game_id: gameId,
        session_id: sessionId,
        turn_id: 'v2',
        npc_id: 'zenon',
        voice_id: 'kanar',
        pause_after_transcript: true,
      }),
    );
    ws.send(fakeAudio);
    ws.send(JSON.stringify({ type: 'end' }));
    await waitDecision2;

    const waitDone = collectUntil(ws, (f) => f.some((x) => x.kind === 'json' && x.data.event === 'tts_done'));
    ws.send(JSON.stringify({ type: 'continue', user_text: 'Cześć Zenon, mamy zaproszenie VIP!' }));
    const doneFrames = await waitDone;
    assert.ok(doneFrames.some((x) => x.kind === 'json' && x.data.event === 'llm_result'));
    assert.ok(doneFrames.some((x) => x.kind === 'binary'));
  } finally {
    ws.close();
    await fetch(`${HUB_URL}/api/memory/${gameId}/${sessionId}`, { method: 'DELETE' });
  }
});

test('External docs/playground guard & admin shutdown guard enforce strict security', async () => {
  // Live server must return 404 for /admin/shutdown by default
  const shutdownRes = await fetch(`${HUB_URL}/admin/shutdown`, { method: 'POST' });
  assert.equal(shutdownRes.status, 404);

  // In-process verification of requireExternalDocsAccessMiddleware when api_key is set
  const cfg = structuredClone(loadSettings(process.cwd()));
  cfg.security.api_key = 'top-secret-key';
  cfg.security.restrict_docs_and_playground_externally = true;
  const guard = requireExternalDocsAccessMiddleware(cfg);

  const runGuard = (headers: Record<string, string>, query: Record<string, string>) => {
    let status = 200;
    let passed = false;
    const req = { socket: { remoteAddress: '127.0.0.1' }, headers, query } as unknown as Request;
    const res = {
      status(code: number) {
        status = code;
        return { json() {} };
      },
    } as unknown as Response;
    guard(req, res, () => {
      passed = true;
    });
    return { status, passed };
  };

  // External without key -> 401
  assert.deepEqual(runGuard({ 'cf-connecting-ip': '203.0.113.9' }, {}), { status: 401, passed: false });
  // External with ?api_key= -> allowed
  assert.deepEqual(runGuard({ 'cf-connecting-ip': '203.0.113.9' }, { api_key: 'top-secret-key' }), {
    status: 200,
    passed: true,
  });
  // Localhost without key -> allowed
  assert.deepEqual(runGuard({}, {}), { status: 200, passed: true });

  // Admin guard requires matching X-Admin-Key when enabled
  cfg.security.admin.enabled = true;
  cfg.security.admin.admin_key = 'adm-999';
  const adminGuard = requireAdminMiddleware(cfg);
  let adminStatus = 200;
  let adminPassed = false;
  adminGuard(
    { headers: { 'x-admin-key': 'wrong' } } as unknown as Request,
    { status(c: number) { adminStatus = c; return { json() {} }; } } as unknown as Response,
    () => { adminPassed = true; },
  );
  assert.equal(adminStatus, 401);
  assert.equal(adminPassed, false);
});
