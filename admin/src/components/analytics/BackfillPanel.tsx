'use client';

/**
 * «Історичний імпорт замовлень» — a SEPARATE admin operation from
 * «Оновити статистику».
 *
 * Refreshing current statistics must never kick off a months-long historical
 * pull, so this panel has its own explicit action, its own endpoints
 * (`/orders/backfill`) and its own progress lifecycle.
 *
 * Behaviour that matters:
 *  * the date range is explicit and never auto-started;
 *  * progress comes from the backend `sync_runs` rows, so a browser refresh
 *    recovers the run instead of losing it (or allowing a duplicate start);
 *  * the analytics dashboard is refetched ONLY on a terminal state, never on
 *    every progress tick;
 *  * a percentage is rendered only when the marketplace reported a real
 *    total, otherwise it shows "Оброблено: N" with no invented denominator;
 *  * nothing here ever touches marketplace credentials or customer data.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '@/lib/api';
import { Button, Input, useToast } from '@/components/ui';
import { Panel } from './parts';
import {
  BACKFILL_CHANNELS,
  BACKFILL_MAX_DAYS,
  BACKFILL_POLL_INTERVAL_MS,
  BACKFILL_START_PATH,
  BACKFILL_STATUS_PATH,
  backfillPercent,
  defaultBackfillRange,
  describeBackfillOutcome,
  reduceBackfillState,
  validateBackfillRange,
} from '@/lib/analytics';
import type {
  BackfillChannel,
  BackfillChannelStatus,
  BackfillRunState,
  BackfillStartResponse,
  BackfillStatusResponse,
} from '@/lib/analytics';

const CHANNEL_LABELS: Record<string, string> = { prom: 'Prom.ua', rozetka: 'Rozetka' };

export function BackfillPanel({ onImported }: { onImported: () => void }) {
  const toast = useToast();
  const initial = defaultBackfillRange(new Date());

  const [from, setFrom] = useState(initial.from);
  const [to, setTo] = useState(initial.to);
  const [channels, setChannels] = useState<BackfillChannel[]>([...BACKFILL_CHANNELS]);
  const [state, setState] = useState<BackfillRunState>('idle');
  const [status, setStatus] = useState<BackfillStatusResponse | null>(null);
  const [error, setError] = useState('');
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const runIdsRef = useRef<number[]>([]);

  const stopPolling = useCallback(() => {
    if (timerRef.current) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);
  useEffect(() => stopPolling, [stopPolling]);

  const readStatus = useCallback(async () => {
    try {
      const s = await api.get<BackfillStatusResponse>(BACKFILL_STATUS_PATH);
      setStatus(s);
      setError('');
      return s;
    } catch (e) {
      setError((e as Error).message);
      return null;
    }
  }, []);

  // Recover state on mount so a page refresh mid-import still shows the run.
  useEffect(() => {
    void readStatus();
  }, [readStatus]);

  const poll = useCallback(
    (runIds: number[]) => {
      timerRef.current = setTimeout(async () => {
        const s = await readStatus();
        if (!s) {
          setState('failed');
          return;
        }
        const next = reduceBackfillState(s);
        if (next === 'polling') {
          setState('polling');
          poll(runIds);
          return;
        }
        setState(next);
        const message = describeBackfillOutcome(s, next);
        toast.push(next === 'succeeded' ? 'success' : 'error', message);
        // Refresh the analytics ONCE, on a terminal state only — never per tick.
        if (next === 'succeeded' || next === 'partial') onImported();
      }, BACKFILL_POLL_INTERVAL_MS);
    },
    [readStatus, toast, onImported],
  );

  const start = useCallback(() => {
    if (state === 'starting' || state === 'polling') return; // no double start
    const check = validateBackfillRange(from, to, channels);
    if (!check.ok) {
      setError(check.error);
      return;
    }
    setError('');
    setState('starting');
    api
      .post<BackfillStartResponse>(BACKFILL_START_PATH, { from, to, channels })
      .then((res) => {
        runIdsRef.current = (res.started || []).map((r) => r.run_id);
        setState('polling');
        poll(runIdsRef.current);
      })
      .catch((e) => {
        // A 409 means an import is already running: attach to it rather than
        // starting a second one.
        if ((e as Error).message.toLowerCase().includes('виконується')) {
          setState('busy');
          poll([]);
          return;
        }
        setState('failed');
        setError((e as Error).message);
      });
  }, [from, to, channels, state, poll]);

  const running = state === 'starting' || state === 'polling' || state === 'busy';
  const toggle = (c: BackfillChannel) =>
    setChannels((prev) => (prev.includes(c) ? prev.filter((x) => x !== c) : [...prev, c]));

  return (
    <Panel
      title="Історичний імпорт замовлень"
      hint="Завантаження замовлень за вибраний період. Не запускається автоматично."
    >
      <div className="flex flex-wrap items-end gap-4">
        <label className="flex flex-col gap-1">
          <span className="text-xs font-medium text-gray-600">Від</span>
          <Input
            type="date"
            value={from}
            max={to}
            onChange={(e) => setFrom(e.target.value)}
            disabled={running}
            aria-label="Дата початку"
          />
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-xs font-medium text-gray-600">До</span>
          <Input
            type="date"
            value={to}
            min={from}
            onChange={(e) => setTo(e.target.value)}
            disabled={running}
            aria-label="Дата кінця"
          />
        </label>

        <fieldset className="flex flex-col gap-1">
          <legend className="text-xs font-medium text-gray-600">Канали</legend>
          <div className="flex gap-3">
            {BACKFILL_CHANNELS.map((c) => (
              <label key={c} className="flex items-center gap-1.5 text-sm text-gray-700">
                <input
                  type="checkbox"
                  checked={channels.includes(c)}
                  onChange={() => toggle(c)}
                  disabled={running}
                />
                {CHANNEL_LABELS[c]}
              </label>
            ))}
          </div>
        </fieldset>

        <Button onClick={start} loading={running} disabled={running}>
          Запустити історичний імпорт
        </Button>
      </div>

      {error && (
        <p role="alert" className="mt-3 text-sm text-red-600">
          {error}
        </p>
      )}

      {status && (
        <div className="mt-4 space-y-3">
          {status.items
            .filter((i) => i.run_id != null)
            .map((item) => (
              <BackfillRow key={item.channel} item={item} />
            ))}
          <p className="text-xs text-gray-500">
            Максимальний період за один імпорт: {status.max_days ?? BACKFILL_MAX_DAYS} дн.
          </p>
        </div>
      )}
    </Panel>
  );
}

function BackfillRow({ item }: { item: BackfillChannelStatus }) {
  const pct = backfillPercent(item);
  return (
    <div className="border border-gray-200 rounded-md p-3">
      <div className="flex items-baseline justify-between gap-2 flex-wrap">
        <span className="text-sm font-medium text-gray-800">
          {CHANNEL_LABELS[item.channel] ?? item.channel}
        </span>
        <span className="text-xs text-gray-500">
          {item.date_from} — {item.date_to}
        </span>
      </div>

      {/* No bar at all without a marketplace-reported total: an invented
          percentage would be worse than none. */}
      {pct !== null && (
        <div className="mt-2 h-2 rounded bg-gray-100 overflow-hidden">
          <div className="h-full bg-blue-500 rounded" style={{ width: `${pct}%` }} />
        </div>
      )}

      <dl className="mt-2 grid grid-cols-2 sm:grid-cols-4 gap-x-4 gap-y-1 text-xs">
        <Stat
          label="Оброблено"
          value={item.processed}
          suffix={pct !== null ? ` (${pct}%)` : ''}
        />
        <Stat label="Створено" value={item.created} />
        <Stat label="Оновлено" value={item.updated} />
        <Stat label="Помилки" value={item.errors} tone={item.errors ? 'red' : 'gray'} />
      </dl>

      {item.current_operation && (
        <p className="mt-2 text-xs text-gray-500">{item.current_operation}</p>
      )}
    </div>
  );
}

function Stat({
  label, value, suffix = '', tone = 'gray',
}: { label: string; value: number; suffix?: string; tone?: 'gray' | 'red' }) {
  return (
    <div>
      <dt className="text-gray-400">{label}</dt>
      <dd className={`tabular-nums ${tone === 'red' ? 'text-red-600' : 'text-gray-800'}`}>
        {value.toLocaleString('uk-UA')}
        {suffix}
      </dd>
    </div>
  );
}
