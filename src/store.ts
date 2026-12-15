export type MemoryMode = 'session_chronicle' | 'npc_private' | 'none';

export interface ChronicleItem {
  id: number;
  game_id: string;
  session_id: string;
  text: string;
  source: string;
  npc_id: string | null;
  turn_id: string | null;
  created_at: number;
}

export interface ChatMessage {
  id: number;
  role: 'user' | 'assistant';
  content: string;
  created_at: number;
  summarized: boolean;
}

export interface NpcStateRecord {
  summary: string | null;
  world_context: string | null;
  updated_at: number;
}

export interface PlayerRecord {
  player_id: string;
  name: string | null;
  score: number;
  updated_at: number;
}

export interface ScoreEventRecord {
  id: number;
  player_id: string;
  delta: number;
  total: number;
  reason: string | null;
  source: string;
  npc_id: string | null;
  turn_id: string | null;
  created_at: number;
}

export interface ScoreChangeInput {
  player_id: string;
  delta: number;
  reason?: string | null;
}

export interface AppliedScoreChange extends ScoreChangeInput {
  total: number;
}

interface SessionBucket {
  chronicle: ChronicleItem[];
  turns: Map<string, ChatMessage[]>;
  npcMessages: Map<string, ChatMessage[]>;
  npcState: Map<string, NpcStateRecord>;
  moods: Map<string, Record<string, unknown>>; // key: `${npcId}\0${playerId}`
  players: Map<string, PlayerRecord>;
  scoreEvents: ScoreEventRecord[];
}

export class MemoryStore {
  private readonly sessions = new Map<string, SessionBucket>();
  private writeChain: Promise<void> = Promise.resolve();
  private nextId = 1;
  readonly chronicleLimit: number;
  readonly npcHistoryLimit: number;
  readonly turnHistoryLimit: number;

  constructor(chronicleLimit = 30, npcHistoryLimit = 12, turnHistoryLimit = 12) {
    this.chronicleLimit = chronicleLimit;
    this.npcHistoryLimit = npcHistoryLimit;
    this.turnHistoryLimit = turnHistoryLimit;
  }

  /** Serializes concurrent multi-step state mutations in strict FIFO order. */
  async withWriteLock<T>(fn: () => T | Promise<T>): Promise<T> {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const prev = this.writeChain;
    this.writeChain = prev.then(() => gate);
    await prev;
    try {
      return await fn();
    } finally {
      release();
    }
  }

  private bucket(gameId: string, sessionId: string): SessionBucket {
    const key = `${gameId}\0${sessionId}`;
    let b = this.sessions.get(key);
    if (!b) {
      b = {
        chronicle: [],
        turns: new Map(),
        npcMessages: new Map(),
        npcState: new Map(),
        moods: new Map(),
        players: new Map(),
        scoreEvents: [],
      };
      this.sessions.set(key, b);
    }
    return b;
  }

  private now(): number {
    return Date.now() / 1000;
  }

  addChronicle(
    gameId: string,
    sessionId: string,
    text: string,
    source = 'game',
    npcId: string | null = null,
    turnId: string | null = null,
  ): number {
    const b = this.bucket(gameId, sessionId);
    const id = this.nextId++;
    b.chronicle.push({
      id,
      game_id: gameId,
      session_id: sessionId,
      text: text.trim(),
      source,
      npc_id: npcId,
      turn_id: turnId,
      created_at: this.now(),
    });
    return id;
  }

  getChronicle(gameId: string, sessionId: string, limit?: number): ChronicleItem[] {
    const b = this.bucket(gameId, sessionId);
    const lim = limit ?? this.chronicleLimit;
    return b.chronicle.slice(-lim);
  }

  addExchange(
    gameId: string,
    sessionId: string,
    scope: 'turn' | 'npc',
    scopeId: string,
    user: string,
    assistant: string,
  ): void {
    const b = this.bucket(gameId, sessionId);
    const map = scope === 'turn' ? b.turns : b.npcMessages;
    let list = map.get(scopeId);
    if (!list) {
      list = [];
      map.set(scopeId, list);
    }
    const ts = this.now();
    list.push({ id: this.nextId++, role: 'user', content: user, created_at: ts, summarized: false });
    list.push({ id: this.nextId++, role: 'assistant', content: assistant, created_at: ts + 1e-6, summarized: false });
  }

  getHistory(
    gameId: string,
    sessionId: string,
    scope: 'turn' | 'npc',
    scopeId: string,
    exchanges: number,
  ): Array<{ role: 'user' | 'assistant'; content: string }> {
    const b = this.bucket(gameId, sessionId);
    const list = (scope === 'turn' ? b.turns : b.npcMessages).get(scopeId) ?? [];
    const active = list.filter((m) => !m.summarized).slice(-(exchanges * 2));
    return active.map((m) => ({ role: m.role, content: m.content }));
  }

  dialog(
    gameId: string,
    sessionId: string,
    scope: 'turn' | 'npc',
    scopeId: string,
    limit = 60,
  ): Array<{ role: 'user' | 'assistant'; content: string }> {
    const b = this.bucket(gameId, sessionId);
    const list = (scope === 'turn' ? b.turns : b.npcMessages).get(scopeId) ?? [];
    return list.slice(-limit).map((m) => ({ role: m.role, content: m.content }));
  }

  getNpcState(gameId: string, sessionId: string, npcId: string): { summary: string | null; world_context: string | null } {
    const rec = this.bucket(gameId, sessionId).npcState.get(npcId);
    return rec ? { summary: rec.summary, world_context: rec.world_context } : { summary: null, world_context: null };
  }

  setNpcState(
    gameId: string,
    sessionId: string,
    npcId: string,
    summary?: string | null,
    worldContext?: string | null,
  ): { summary: string | null; world_context: string | null } {
    const b = this.bucket(gameId, sessionId);
    const cur = this.getNpcState(gameId, sessionId, npcId);
    const nextSummary = summary !== undefined ? summary : cur.summary;
    const nextWorld = worldContext !== undefined ? worldContext : cur.world_context;
    b.npcState.set(npcId, { summary: nextSummary, world_context: nextWorld, updated_at: this.now() });
    return { summary: nextSummary, world_context: nextWorld };
  }

  getMood(gameId: string, sessionId: string, npcId: string, playerId = ''): Record<string, unknown> {
    const key = `${npcId}\0${playerId || ''}`;
    return { ...(this.bucket(gameId, sessionId).moods.get(key) ?? {}) };
  }

  setMood(
    gameId: string,
    sessionId: string,
    npcId: string,
    playerId: string,
    values: Record<string, unknown>,
    replace = false,
  ): Record<string, unknown> {
    const key = `${npcId}\0${playerId || ''}`;
    const b = this.bucket(gameId, sessionId);
    const next = replace ? { ...values } : { ...(b.moods.get(key) ?? {}), ...values };
    b.moods.set(key, next);
    return { ...next };
  }

  allMoods(gameId: string, sessionId: string): Record<string, Record<string, Record<string, unknown>>> {
    const b = this.bucket(gameId, sessionId);
    const out: Record<string, Record<string, Record<string, unknown>>> = {};
    for (const [k, data] of b.moods.entries()) {
      const [npcId, pid] = k.split('\0');
      if (!out[npcId]) out[npcId] = {};
      out[npcId][pid || '*'] = { ...data };
    }
    return out;
  }

  getPlayers(gameId: string, sessionId: string): Array<{ player_id: string; name: string | null; score: number }> {
    const b = this.bucket(gameId, sessionId);
    return [...b.players.values()]
      .sort((a, c) => (c.score - a.score) || a.player_id.localeCompare(c.player_id))
      .map((p) => ({ player_id: p.player_id, name: p.name, score: p.score }));
  }

  ensurePlayer(gameId: string, sessionId: string, playerId: string, name?: string | null): void {
    const b = this.bucket(gameId, sessionId);
    const cur = b.players.get(playerId);
    if (!cur) {
      b.players.set(playerId, {
        player_id: playerId,
        name: name ?? null,
        score: 0,
        updated_at: this.now(),
      });
    } else if (name !== undefined && name !== null) {
      cur.name = name;
      cur.updated_at = this.now();
    }
  }

  setPlayer(
    gameId: string,
    sessionId: string,
    playerId: string,
    score?: number | null,
    name?: string | null,
    reason?: string | null,
  ): { player_id: string; name: string | null; score: number } {
    this.ensurePlayer(gameId, sessionId, playerId, name);
    const b = this.bucket(gameId, sessionId);
    const p = b.players.get(playerId)!;
    if (score !== undefined && score !== null && score !== p.score) {
      this.applyOne(gameId, sessionId, playerId, score - p.score, reason || 'ustawione przez grę', 'game', null, null);
    }
    return { player_id: p.player_id, name: p.name, score: p.score };
  }

  private applyOne(
    gameId: string,
    sessionId: string,
    playerId: string,
    delta: number,
    reason: string | null,
    source: string,
    npcId: string | null,
    turnId: string | null,
  ): number {
    this.ensurePlayer(gameId, sessionId, playerId);
    const b = this.bucket(gameId, sessionId);
    const p = b.players.get(playerId)!;
    p.score += delta;
    p.updated_at = this.now();
    b.scoreEvents.push({
      id: this.nextId++,
      player_id: playerId,
      delta,
      total: p.score,
      reason,
      source,
      npc_id: npcId,
      turn_id: turnId,
      created_at: p.updated_at,
    });
    return p.score;
  }

  applyScoreChanges(
    gameId: string,
    sessionId: string,
    changes: ScoreChangeInput[],
    source: string,
    npcId: string | null = null,
    turnId: string | null = null,
  ): AppliedScoreChange[] {
    return changes.map((c) => {
      const delta = Math.trunc(c.delta);
      const total = this.applyOne(gameId, sessionId, c.player_id, delta, c.reason ?? null, source, npcId, turnId);
      return { ...c, delta, total };
    });
  }

  scoreHistory(gameId: string, sessionId: string, limit = 100): Array<Omit<ScoreEventRecord, 'id'>> {
    const b = this.bucket(gameId, sessionId);
    return b.scoreEvents.slice(-limit).map(({ id: _id, ...rest }) => rest);
  }

  buildMessages(params: {
    mode: MemoryMode;
    gameId: string;
    sessionId: string;
    systemPrompt: string;
    userText: string;
    npcId?: string | null;
    turnId?: string | null;
    worldContext?: string | null;
  }): Array<{ role: 'system' | 'user' | 'assistant'; content: string }> {
    const systemParts: string[] = params.systemPrompt?.trim() ? [params.systemPrompt.trim()] : [];
    let history: Array<{ role: 'user' | 'assistant'; content: string }> = [];

    if (params.mode === 'session_chronicle') {
      if (params.worldContext) {
        systemParts.push(`KONTEKST ŚWIATA:\n${params.worldContext.trim()}`);
      }
      const chron = this.getChronicle(params.gameId, params.sessionId);
      if (chron.length) {
        systemParts.push('KRONIKA SESJI (co się wydarzyło wcześniej):\n' + chron.map((c) => `- ${c.text}`).join('\n'));
      }
      if (params.turnId) {
        history = this.getHistory(params.gameId, params.sessionId, 'turn', params.turnId, this.turnHistoryLimit);
      }
    } else if (params.mode === 'npc_private') {
      if (!params.npcId) {
        throw new Error('Tryb npc_private wymaga npc_id.');
      }
      const st = this.getNpcState(params.gameId, params.sessionId, params.npcId);
      const wc = params.worldContext || st.world_context;
      if (params.worldContext && params.worldContext !== st.world_context) {
        this.setNpcState(params.gameId, params.sessionId, params.npcId, undefined, params.worldContext);
      }
      if (wc) {
        systemParts.push(`KONTEKST ŚWIATA:\n${wc.trim()}`);
      }
      const chron = this.getChronicle(params.gameId, params.sessionId);
      if (chron.length) {
        systemParts.push(
          'CO WIADOMO W ŚWIECIE (wspólne zdarzenia, znane wszystkim):\n' + chron.map((c) => `- ${c.text}`).join('\n'),
        );
      }
      if (st.summary) {
        systemParts.push(`CO PAMIĘTASZ Z WCZEŚNIEJSZYCH ROZMÓW Z GRACZEM:\n${st.summary}`);
      }
      history = this.getHistory(params.gameId, params.sessionId, 'npc', params.npcId, this.npcHistoryLimit);
    } else if (params.worldContext) {
      systemParts.push(`KONTEKST ŚWIATA:\n${params.worldContext.trim()}`);
    }

    const msgs: Array<{ role: 'system' | 'user' | 'assistant'; content: string }> = [];
    if (systemParts.length) {
      msgs.push({ role: 'system', content: systemParts.join('\n\n') });
    }
    msgs.push(...history);
    msgs.push({ role: 'user', content: params.userText });
    return msgs;
  }

  saveTurn(params: {
    mode: MemoryMode;
    gameId: string;
    sessionId: string;
    npcId?: string | null;
    turnId?: string | null;
    userText: string;
    assistantRaw: string;
    chronicleNote?: string | null;
  }): number | null {
    if (params.mode === 'session_chronicle') {
      if (params.turnId) {
        this.addExchange(params.gameId, params.sessionId, 'turn', params.turnId, params.userText, params.assistantRaw);
      }
      if (params.chronicleNote && params.chronicleNote.trim()) {
        return this.addChronicle(
          params.gameId,
          params.sessionId,
          params.chronicleNote,
          'llm',
          params.npcId ?? null,
          params.turnId ?? null,
        );
      }
    } else if (params.mode === 'npc_private' && params.npcId) {
      this.addExchange(params.gameId, params.sessionId, 'npc', params.npcId, params.userText, params.assistantRaw);
      if (params.chronicleNote && params.chronicleNote.trim()) {
        return this.addChronicle(
          params.gameId,
          params.sessionId,
          params.chronicleNote,
          'llm',
          params.npcId,
          params.turnId ?? null,
        );
      }
    }
    return null;
  }

  dump(gameId: string, sessionId: string) {
    const b = this.bucket(gameId, sessionId);
    const turns: Record<string, Array<{ role: string; content: string; at: number; summarized: boolean }>> = {};
    for (const [tid, list] of b.turns.entries()) {
      turns[tid] = list.map((m) => ({ role: m.role, content: m.content, at: m.created_at, summarized: m.summarized }));
    }
    const npcs: Record<
      string,
      { summary: string | null; world_context: string | null; history: Array<{ role: string; content: string; at: number; summarized: boolean }> }
    > = {};
    const npcIds = new Set([...b.npcState.keys(), ...b.npcMessages.keys()]);
    for (const npcId of npcIds) {
      const st = b.npcState.get(npcId);
      const hist = (b.npcMessages.get(npcId) ?? []).map((m) => ({
        role: m.role,
        content: m.content,
        at: m.created_at,
        summarized: m.summarized,
      }));
      npcs[npcId] = {
        summary: st?.summary ?? null,
        world_context: st?.world_context ?? null,
        history: hist,
      };
    }
    return {
      game_id: gameId,
      session_id: sessionId,
      chronicle: [...b.chronicle],
      players: this.getPlayers(gameId, sessionId),
      moods: this.allMoods(gameId, sessionId),
      turns,
      npcs,
    };
  }

  reset(gameId: string, sessionId: string, npcId?: string | null, turnId?: string | null): Record<string, number> {
    const b = this.bucket(gameId, sessionId);
    const counts: Record<string, number> = {};
    if (npcId) {
      counts.messages = (b.npcMessages.get(npcId) ?? []).length;
      b.npcMessages.delete(npcId);
      counts.npc_state = b.npcState.delete(npcId) ? 1 : 0;
    } else if (turnId) {
      counts.messages = (b.turns.get(turnId) ?? []).length;
      b.turns.delete(turnId);
    } else {
      counts.chronicle = b.chronicle.length;
      let msgCount = 0;
      for (const l of b.turns.values()) msgCount += l.length;
      for (const l of b.npcMessages.values()) msgCount += l.length;
      counts.messages = msgCount;
      counts.npc_state = b.npcState.size;
      counts.players = b.players.size;
      counts.score_events = b.scoreEvents.length;
      counts.npc_mood = b.moods.size;
      b.chronicle = [];
      b.turns.clear();
      b.npcMessages.clear();
      b.npcState.clear();
      b.players.clear();
      b.scoreEvents = [];
      b.moods.clear();
    }
    return counts;
  }
}
