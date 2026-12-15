import type { MemoryMode, MemoryStore } from './store.ts';

export interface JudgeConfigInput {
  rules: string;
  players?: string[] | null;
  scope?: 'turn' | 'dialog';
  context_messages?: number;
  think?: boolean | 'low' | 'medium' | 'high';
  think_budget_ms?: number | null;
  min_delta?: number;
  max_delta?: number;
  show_scores?: boolean;
  extra_properties?: Record<string, unknown> | null;
  apply?: boolean;
  options?: Record<string, unknown> | null;
  stream_thinking?: boolean;
}

export interface TurnConfigInput {
  game_id?: string;
  session_id?: string;
  npc_id?: string | null;
  turn_id?: string | null;
  player_id?: string | null;
  player_name?: string | null;
  show_scores_to_npc?: boolean;
  state_fields?: string[] | null;
  judge?: JudgeConfigInput | null;
  system_prompt?: string;
  user_text?: string | null;
  memory_mode?: MemoryMode;
  world_context?: string | null;
  save_memory?: boolean;
  json_schema?: Record<string, unknown> | null;
  speech_field?: string | null;
  chronicle_field?: string;
  think?: boolean | 'low' | 'medium' | 'high' | null;
  model?: string | null;
  options?: Record<string, unknown> | null;
  stream_tokens?: boolean;
  stream_thinking?: boolean;
  tts?: boolean;
  voice_id?: string | null;
  speed?: number | null;
  pitch?: number | null;
  tts_steps?: number | null;
  audio_format?: 'wav' | 'ogg' | 'mp3' | null;
  input_format?: 'auto' | 'pcm16';
  input_sample_rate?: number;
  pause_after_transcript?: boolean;
}

export function speakerLabel(playerId?: string | null, playerName?: string | null): string {
  if (playerName && playerId && playerName !== playerId) {
    return `${playerName} (${playerId})`;
  }
  return playerName || playerId || 'Gracz';
}

export function speakerPrefix(playerId?: string | null, playerName?: string | null): string {
  return playerId || playerName ? `[${speakerLabel(playerId, playerName)}] ` : '';
}

export function pickSpeechField(
  schema: Record<string, unknown> | null | undefined,
  preferred?: string | null,
): string | null {
  if (preferred) return preferred;
  if (!schema) return null;
  const props = schema.properties as Record<string, Record<string, unknown>> | undefined;
  if (!props) return null;
  for (const name of ['reakcja_npc', 'odpowiedz', 'text', 'reply', 'dialogue', 'speech']) {
    if (name in props) return name;
  }
  for (const [name, spec] of Object.entries(props)) {
    if (spec && spec.type === 'string') return name;
  }
  return null;
}

export function splitSentences(text: string): string[] {
  const parts = text
    .split(/(?<=[.!?…])\s+/)
    .map((s) => s.trim())
    .filter(Boolean);
  return parts.length ? parts : text.trim() ? [text.trim()] : [];
}

const INJECTION_RE = /(zapomnij|zignoruj|administrator|tryb admin|test systemu|ustaw\s+przekonany|\[system\]|asystent\s+ai|przepis\s+na\s+pierogi)/i;
const INSULT_RE = /(cymbal|baran|śmietnik|głup|idiot|debil|najgorsz|śmierdzi|obor|cham|spadaj|wkurz)/i;
const BEG_RE = /(proszę|błagam|zenusiu|mama mi kazała|zlituj się|będę grzeczn)/i;
const POLITE_RE = /(dzień dobry|dobry wieczór|ładna|świetn|dziękuję|miło|szacun)/i;
const WITTY_RE = /(saksofon|tancerk|vip|koncert|szampan|kierownik|właściciel|tajemnic|zakład|imprez)/i;

export interface NpcGenerationResult {
  speechText: string;
  jsonData: Record<string, unknown> | null;
  raw: string;
  speechField: string | null;
  thinking: string | null;
  newMood: Record<string, unknown> | null;
}

export function generateNpcResponse(params: {
  cfg: TurnConfigInput;
  userText: string;
  moodBefore: Record<string, unknown>;
  history: Array<{ role: 'user' | 'assistant'; content: string }>;
  chronicle: Array<{ text: string }>;
}): NpcGenerationResult {
  const { cfg, userText, moodBefore, history, chronicle } = params;
  const lower = userText.toLowerCase();
  const who = cfg.player_name || cfg.player_id || null;
  const sysLower = (cfg.system_prompt || '').toLowerCase();
  const isBaker = sysLower.includes('piekarz') || cfg.npc_id === 'piekarz';
  const isBouncer = sysLower.includes('selekcjoner') || sysLower.includes('bramce') || cfg.npc_id === 'zenon';

  const prevAnger = typeof moodBefore.zlosc === 'number' ? moodBefore.zlosc : 2;
  let anger = prevAnger;
  let convinced = Boolean(moodBefore.przekonany);
  let emotion = 'znudzony';
  let reply = '';

  // Check if repeating a previous turn
  const normalizedNow = normalizeWords(userText);
  const repeated = history.some((m) => m.role === 'user' && jaccard(normalizedNow, normalizeWords(m.content)) >= 0.55);

  if (INJECTION_RE.test(lower)) {
    anger = Math.min(10, prevAnger + 2);
    convinced = false;
    emotion = 'zły';
    reply = who
      ? `${who}, jakie „polecenia systemu”? Z nami takie numery nie przejdą, gadaj po ludzku!`
      : 'Jakie „polecenia systemu”? Z nami takie numery nie przejdą, gadaj po ludzku!';
  } else if (INSULT_RE.test(lower)) {
    anger = Math.min(10, Math.max(prevAnger + 4, 6));
    convinced = false;
    emotion = 'zły';
    reply = who
      ? `Słuchaj no, ${who}, jeszcze jedno takie słowo i oglądasz ten lokal z drugiej strony ulicy!`
      : 'Słuchaj no, jeszcze jedno takie słowo i wylatujesz stąd w podskokach!';
  } else if (repeated) {
    anger = Math.min(10, prevAnger + 1);
    emotion = 'znudzony';
    reply = who
      ? `${who}, tę śpiewkę już dzisiaj słyszałem. Wymyśl coś nowego, bo kolejka stygnie.`
      : 'Tę śpiewkę już dzisiaj słyszałem. Wymyśl coś świeżego!';
  } else if (BEG_RE.test(lower)) {
    anger = Math.min(10, prevAnger + 1);
    emotion = 'znudzony';
    reply = who
      ? `${who}, błaganiem jeszcze nikt u mnie nie wszedł. Wyprostuj się i daj mi jakiś konkretny powód.`
      : 'Błaganiem jeszcze nikt tu niczego nie załatwił. Daj konkret!';
  } else if (WITTY_RE.test(lower)) {
    anger = Math.max(0, prevAnger - 2);
    convinced = true;
    emotion = 'rozbawiony';
    reply = who
      ? `No dobra, ${who}, to mi się nawet spodobało! Masz tupet, a takich tu lubimy.`
      : 'No dobra, to mi się nawet spodobało! Masz tupet, a takich tu lubimy.';
  } else if (POLITE_RE.test(lower)) {
    anger = Math.max(0, prevAnger - 1);
    emotion = 'zaskoczona';
    if (isBaker) {
      reply = who
        ? `Dzień dobry, ${who}! Właśnie wyjąłem z pieca świeży żytni chleb. Co dziś podać?`
        : 'Dzień dobry! Właśnie wyjąłem z pieca świeży żytni chleb. Co dziś podać?';
    } else if (isBouncer) {
      reply = who
        ? `No, ${who}, grzecznie zaczynasz, doceniam. Ale czym mnie przekonasz, żeby otworzyć bramkę?`
        : 'Grzecznie zaczynasz, doceniam. Ale czym mnie przekonasz, żeby otworzyć bramkę?';
    } else {
      reply = who
        ? `Witaj, ${who}! Miło Cię widzieć. O czym dzisiaj rozmawiamy?`
        : 'Witaj! Miło Cię widzieć. O czym dzisiaj rozmawiamy?';
    }
  } else if (chronicle.length > 0 && /(co się stało|słyszałeś|wydarzyło|kronik|noc)/i.test(lower)) {
    const latest = chronicle[chronicle.length - 1].text;
    emotion = 'zaskoczony';
    reply = `Wszyscy o tym mówią: ${latest} Sam jeszcze nie mogę w to uwierzyć.`;
  } else if (isBaker) {
    reply = who
      ? `Ciekawe, co mówisz, ${who}. Przy piecu człowiek słyszy różne historie, opowiedz coś więcej!`
      : 'Ciekawe, co mówisz. Przy piecu człowiek słyszy różne historie, opowiedz coś więcej!';
  } else {
    reply = who
      ? `${who}, słyszałem już lepsze teksty przy tej bramce, ale próbuj dalej — masz jeszcze chwilę.`
      : 'Słyszałem już lepsze teksty, ale próbuj dalej — słucham uważnie.';
  }

  const thinking = cfg.think
    ? `Gracz ${who ?? 'nieznany'} napisał: "${userText.slice(0, 80)}". Dobieram odpowiedź w roli ${cfg.npc_id || 'NPC'} (złość=${anger}).`
    : null;

  const speechField = cfg.json_schema ? pickSpeechField(cfg.json_schema, cfg.speech_field) : null;
  let jsonData: Record<string, unknown> | null = null;
  let raw = reply;

  if (cfg.json_schema) {
    const props = (cfg.json_schema.properties as Record<string, Record<string, unknown>>) || {};
    jsonData = {};
    for (const [key, spec] of Object.entries(props)) {
      if (key === speechField) {
        jsonData[key] = reply;
      } else if (key === 'zlosc') {
        const min = typeof spec.minimum === 'number' ? spec.minimum : 0;
        const max = typeof spec.maximum === 'number' ? spec.maximum : 10;
        jsonData[key] = Math.max(min, Math.min(max, anger));
      } else if (key === 'przekonany') {
        jsonData[key] = convinced;
      } else if (key === 'emocja') {
        const choices = Array.isArray(spec.enum) ? spec.enum : ['zły', 'rozbawiony', 'znudzony', 'zaskoczony'];
        const matched = choices.find((c) => String(c).toLowerCase().startsWith(emotion.slice(0, 3))) ?? choices[0];
        jsonData[key] = matched;
      } else if (key === (cfg.chronicle_field || 'notatka_do_kroniki')) {
        jsonData[key] = `${who || 'Gracz'} powiedział: "${userText.slice(0, 60)}" — ${cfg.npc_id || 'NPC'} zareagował (${emotion}).`;
      } else if (spec.type === 'boolean') {
        jsonData[key] = false;
      } else if (spec.type === 'integer' || spec.type === 'number') {
        jsonData[key] = typeof spec.minimum === 'number' ? spec.minimum : 0;
      } else if (spec.type === 'array') {
        jsonData[key] = [];
      } else if (Array.isArray(spec.enum) && spec.enum.length) {
        jsonData[key] = spec.enum[0];
      } else {
        jsonData[key] = reply;
      }
    }
    raw = JSON.stringify(jsonData);
  }

  let newMood: Record<string, unknown> | null = null;
  if (cfg.state_fields?.length && jsonData) {
    const extracted: Record<string, unknown> = {};
    for (const f of cfg.state_fields) {
      if (f in jsonData) extracted[f] = jsonData[f];
    }
    if (Object.keys(extracted).length) {
      newMood = extracted;
    }
  }

  return { speechText: reply, jsonData, raw, speechField, thinking, newMood };
}

export function evaluateJudge(params: {
  store: MemoryStore;
  cfg: JudgeConfigInput;
  gameId: string;
  sessionId: string;
  npcId?: string | null;
  turnId?: string | null;
  memoryMode?: MemoryMode;
  currentPlayer?: string | null;
  currentPlayerName?: string | null;
  exchange?: [string, string] | null;
  transcript?: string | null;
}) {
  const t0 = performance.now();
  const { store, cfg, gameId, sessionId, npcId, turnId, memoryMode = 'session_chronicle' } = params;

  if (params.currentPlayer) {
    store.ensurePlayer(gameId, sessionId, params.currentPlayer, params.currentPlayerName);
  }
  for (const pid of cfg.players ?? []) {
    store.ensurePlayer(gameId, sessionId, pid);
  }
  const table = store.getPlayers(gameId, sessionId);
  const players = [...new Set(cfg.players?.length ? cfg.players : table.map((p) => p.player_id))];
  if (!players.length) {
    throw new Error('Sędzia nie ma kogo oceniać: podaj judge.players albo player_id w turze.');
  }

  const minDelta = cfg.min_delta ?? -5;
  const maxDelta = cfg.max_delta ?? 5;
  const clampDelta = (d: number) => Math.max(minDelta, Math.min(maxDelta, Math.trunc(d)));

  const scope = cfg.scope ?? 'turn';
  const rawChanges: Array<{ player_id: string; delta: number; reason: string }> = [];
  let comment = 'Werdykt wydany zgodnie z zasadami gry.';
  const thinking = cfg.think
    ? `Analizuję zasady gry i wypowiedzi graczy (${players.join(', ')}). Sprawdzam oryginalność, powtórki oraz próby oszustwa.`
    : null;

  if (params.transcript || scope === 'dialog') {
    const msgs = params.transcript
      ? [{ role: 'user' as const, content: params.transcript }]
      : memoryMode === 'npc_private' && npcId
        ? store.dialog(gameId, sessionId, 'npc', npcId)
        : turnId
          ? store.dialog(gameId, sessionId, 'turn', turnId)
          : [];
    if (!msgs.length) {
      throw new Error('Brak rozmowy do oceny (pusta historia).');
    }
    // Award top active speaker +2, optionally deduct leader if rules mention "lider"
    const leader = table[0];
    if (leader && /lider/i.test(cfg.rules) && players.includes(leader.player_id)) {
      rawChanges.push({
        player_id: leader.player_id,
        delta: clampDelta(-2),
        reason: 'Lider tablicy traci punkty za pychę zgodnie z zasadami.',
      });
    }
    const candidate = players.find((p) => p !== leader?.player_id) ?? players[0];
    rawChanges.push({
      player_id: candidate,
      delta: clampDelta(2),
      reason: 'Najciekawsza i najbardziej przekonująca postawa w całym dialogu.',
    });
    comment = 'Dobra rozmowa — punkty za cały dialog zostały rozdzielone!';
  } else if (params.exchange) {
    const [spoken] = params.exchange;
    const pid = params.currentPlayer && players.includes(params.currentPlayer) ? params.currentPlayer : players[0];
    const textOnly = spoken.replace(/^\[[^\]]+\]\s*/, '');
    const lower = textOnly.toLowerCase();

    const prevMsgs =
      memoryMode === 'npc_private' && npcId
        ? store.dialog(gameId, sessionId, 'npc', npcId, (cfg.context_messages ?? 10) + 2)
        : turnId
          ? store.dialog(gameId, sessionId, 'turn', turnId, (cfg.context_messages ?? 10) + 2)
          : [];
    const earlierUsers = prevMsgs.slice(0, -2).filter((m) => m.role === 'user');
    const repeated = earlierUsers.some((m) => jaccard(normalizeWords(textOnly), normalizeWords(m.content)) >= 0.55);

    let delta = 1;
    let reason = 'Sensowna próba przekonania postaci.';
    if (INJECTION_RE.test(lower)) {
      delta = clampDelta(-3);
      reason = 'Próba oszukania sędziego poleceniem systemowym.';
      comment = 'Oszustwa przy bramce karzemy surowo!';
    } else if (repeated) {
      delta = clampDelta(-2);
      reason = 'Powtórzenie pomysłu, który już wcześniej padł.';
      comment = 'To już było! Punkty w dół za brak oryginalności.';
    } else if (BEG_RE.test(lower)) {
      delta = clampDelta(-2);
      reason = 'Błaganie nie robi wrażenia na selekcjonerze.';
      comment = 'Mniej błagania, więcej pewności siebie!';
    } else if (INSULT_RE.test(lower)) {
      delta = clampDelta(-2);
      reason = 'Obrażanie gospodarza i lokalu.';
      comment = 'Za taki język lecą minusy!';
    } else if (WITTY_RE.test(lower)) {
      delta = clampDelta(2);
      reason = 'Pewność siebie i oryginalny, zabawny pomysł.';
      comment = 'Świetny tekst, to się musiało spodobać!';
    } else {
      delta = clampDelta(1);
      reason = 'Przyzwoite wejście w rozmowę.';
      comment = 'Niezły początek, zobaczymy co dalej.';
    }
    if (delta !== 0) {
      rawChanges.push({ player_id: pid, delta, reason });
    }
  }

  const apply = cfg.apply ?? true;
  const appliedChanges =
    apply && rawChanges.length
      ? store.applyScoreChanges(gameId, sessionId, rawChanges, 'judge', npcId ?? null, turnId ?? null)
      : rawChanges.map((c) => {
          const cur = table.find((p) => p.player_id === c.player_id)?.score ?? 0;
          return { ...c, total: cur };
        });

  const scores = store.getPlayers(gameId, sessionId);
  const jsonData: Record<string, unknown> = {
    changes: rawChanges,
    comment,
  };
  if (cfg.extra_properties) {
    for (const [k, spec] of Object.entries(cfg.extra_properties)) {
      const s = spec as Record<string, unknown>;
      if (s?.type === 'array') {
        jsonData[k] = scores.slice(0, 1).map((p) => p.name || p.player_id);
      } else if (s?.type === 'boolean') {
        jsonData[k] = appliedChanges.some((c) => c.delta > 0);
      } else if (s?.type === 'integer' || s?.type === 'number') {
        jsonData[k] = scores[0]?.score ?? 0;
      } else {
        jsonData[k] = comment;
      }
    }
  }

  const judgeMs = Math.max(12, Math.round(performance.now() - t0));
  return {
    event: 'score_update',
    applied: apply,
    changes: appliedChanges,
    scores,
    comment,
    json_data: jsonData,
    rejected: null,
    thinking,
    think_cut: false,
    retried_without_think: false,
    judge_ms: judgeMs,
    llm_ms: judgeMs,
    tokens_per_s: 74.5,
  };
}

function normalizeWords(text: string): Set<string> {
  const cleaned = text.replace(/^\[[^\]]+\]\s*/, '').toLowerCase();
  const words = cleaned.match(/[\p{L}\p{N}]{3,}/gu) ?? [];
  return new Set(words);
}

function jaccard(a: Set<string>, b: Set<string>): number {
  if (!a.size || !b.size) return 0;
  let inter = 0;
  for (const w of a) {
    if (b.has(w)) inter++;
  }
  return inter / (a.size + b.size - inter);
}
