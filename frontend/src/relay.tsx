// Shared state: the last message's route, the gateway's state and the
// database rows. Every demo sends through `send`, so the board always shows
// the newest message.

import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { ask, getDb, getState, type AskOptions, type Db, type Reply, type State } from "./api";

interface Relay {
  state: State | null;
  db: Db | null;
  last: Reply | null;
  busy: boolean;
  offline: boolean;
  send: (question: string, opts?: AskOptions) => Promise<Reply>;
  setState: (s: State) => void;
  refresh: () => Promise<Db | null>;
}

const Context = createContext<Relay | null>(null);

export function useRelay(): Relay {
  const r = useContext(Context);
  if (!r) throw new Error("useRelay outside RelayProvider");
  return r;
}

export function RelayProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State | null>(null);
  const [db, setDb] = useState<Db | null>(null);
  const [last, setLast] = useState<Reply | null>(null);
  const [inFlight, setInFlight] = useState(0);
  const [offline, setOffline] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [s, d] = await Promise.all([getState(), getDb()]);
      setState(s);
      setDb(d);
      setOffline(false);
      return d;
    } catch {
      setOffline(true);
      return null;
    }
  }, []);

  const send = useCallback(
    async (question: string, opts?: AskOptions) => {
      setInFlight((n) => n + 1);
      try {
        const reply = await ask(question, opts);
        setLast(reply);
        // The buttons are off until this is done, so the newest row is ours.
        const row = (await refresh())?.tables.calls.rows[0] ?? null;
        return { ...reply, row };
      } finally {
        setInFlight((n) => n - 1);
      }
    },
    [refresh],
  );

  useEffect(() => void refresh(), [refresh]);

  // Count down while a breaker is open, and look for the gateway while it is away.
  const waiting = offline || (state !== null && Object.values(state.providers).some((p) => p.breaker !== "closed"));
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(() => {
      getState().then(
        (s) => {
          setState(s);
          setOffline(false);
        },
        () => setOffline(true),
      );
    }, 1000);
    return () => clearInterval(t);
  }, [waiting]);

  const value = useMemo(
    () => ({ state, db, last, busy: inFlight > 0, offline, send, setState, refresh }),
    [state, db, last, inFlight, offline, send, refresh],
  );
  return <Context.Provider value={value}>{children}</Context.Provider>;
}
