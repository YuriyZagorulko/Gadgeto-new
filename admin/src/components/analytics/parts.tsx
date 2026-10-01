'use client';

/**
 * Presentational building blocks for the sales-analytics dashboard.
 *
 * Pure display: no fetching, no aggregation. Every component accepts already
 * shaped data plus `loading` / `error` / `empty` so each SECTION can degrade
 * independently — a failing products request must never blank the KPI cards.
 */

import React, { useState } from 'react';
import { formatPrice } from '@/lib/format';
import { Spinner, Select } from '@/components/ui';
import {
  ANALYTICS_CHANNELS,
  CHANNEL_LABELS,
  SALES_CHANNEL_KEYS,
  SALES_CHANNEL_LABELS,
  salesSeriesMax,
  salesSeriesValue,
  PERIOD_LABELS,
  PERIOD_PRESETS,
  barWidths,
  describeRow,
  formatBucketDate,
  formatCount,
} from '@/lib/analytics';
import type { ChannelFilter, PeriodPreset, SalesChannelKey, SalesPoint } from '@/lib/analytics';

/* ------------------------------------------------------------------ */
/* Section shell                                                       */
/* ------------------------------------------------------------------ */

export function Panel({
  title,
  hint,
  actions,
  children,
  className = '',
}: {
  title: string;
  hint?: string;
  actions?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section
      className={`bg-white border border-gray-200 rounded-lg p-4 ${className}`}
      aria-label={title}
    >
      <div className="flex items-start justify-between gap-3 mb-3 flex-wrap">
        <div>
          <h3 className="text-sm font-semibold text-gray-900">{title}</h3>
          {hint && <p className="text-xs text-gray-500 mt-0.5">{hint}</p>}
        </div>
        {actions && <div className="flex items-center gap-2">{actions}</div>}
      </div>
      {children}
    </section>
  );
}

/** Neutral placeholder — never an error colour, because "no data" is normal. */
export function PanelSkeleton({ rows = 3, label = 'Завантаження...' }: { rows?: number; label?: string }) {
  return (
    <div className="flex flex-col items-center justify-center py-10 gap-2" role="status" aria-live="polite">
      <Spinner size="md" />
      <span className="text-xs text-gray-500">{label}</span>
      <div className="w-full max-w-sm space-y-2 mt-2" aria-hidden>
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className="h-3 rounded bg-gray-100 animate-pulse" />
        ))}
      </div>
    </div>
  );
}

/** Section-scoped error: keeps the rest of the dashboard usable. */
export function PanelError({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div
      role="alert"
      className="flex flex-col items-center justify-center py-8 gap-3 text-center rounded-md bg-red-50 border border-red-200 px-4"
    >
      <span className="text-sm text-red-700">{message}</span>
      {onRetry && (
        <button
          type="button"
          onClick={onRetry}
          className="text-xs font-medium text-red-800 border border-red-300 bg-white rounded px-3 py-1.5 hover:bg-red-50"
        >
          Спробувати ще раз
        </button>
      )}
    </div>
  );
}

/** Expected, non-error state. Never a fake chart and never a fake zero row. */
export function PanelEmpty({ title, hint }: { title: string; hint?: string }) {
  return (
    <div className="flex flex-col items-center justify-center py-10 text-center">
      <p className="text-sm text-gray-600">{title}</p>
      {hint && <p className="text-xs text-gray-400 mt-1 max-w-sm">{hint}</p>}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* KPI cards                                                           */
/* ------------------------------------------------------------------ */

export type KpiItem = { key: string; label: string; value: string; sub?: string };

export function KpiCards({ items, loading, error, onRetry }: {
  items: KpiItem[];
  loading?: boolean;
  error?: string;
  onRetry?: () => void;
}) {
  if (error) return <PanelError message={error} onRetry={onRetry} />;
  return (
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
      {items.map((k) => (
        <div key={k.key} className="bg-white border border-gray-200 rounded-lg p-4">
          <div className="text-xs text-gray-500">{k.label}</div>
          {loading ? (
            <div className="h-8 w-24 rounded bg-gray-100 animate-pulse mt-1.5" aria-hidden />
          ) : (
            <div className="text-2xl font-bold text-gray-900 mt-1 tabular-nums">{k.value}</div>
          )}
          {k.sub && !loading && <div className="text-xs text-gray-400 mt-0.5">{k.sub}</div>}
        </div>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Sales over time — three channel lines, one point per API bucket      */
/* ------------------------------------------------------------------ */

/**
 * Per-channel presentation. Colours are stock Tailwind values (the design
 * system defines no chart palette), and each line ALSO carries its own dash
 * pattern plus a distinct marker shape, so the three series stay
 * distinguishable without relying on colour alone.
 */
type ChannelStyle = { stroke: string; dash: string };

const CHANNEL_STYLES: Record<SalesChannelKey, ChannelStyle> = {
  website: { stroke: '#2563eb', dash: '' },
  rozetka: { stroke: '#059669', dash: '7 4' },
  prom: { stroke: '#ea580c', dash: '2 4' },
};

// Geometry (viewBox units; the SVG scales responsively via width=100%).
const VB_W = 720;
const VB_H = 260;
const PAD_L = 40;
const PAD_R = 12;
const PAD_T = 12;
const PAD_B = 34;
const PLOT_W = VB_W - PAD_L - PAD_R;
const PLOT_H = VB_H - PAD_T - PAD_B;

/**
 * Integer Y-axis ticks that always cover the data.
 *
 * Order counts are whole numbers, so the step is forced to at least 1 and the
 * returned ticks are strictly increasing. That matters: rounding a fixed
 * 0/25/50/75/100% split instead collapses to duplicates for small maxima
 * (`max = 1` -> `[0, 0, 1, 1, 1]`), which produced duplicate React keys and
 * stacked gridlines/labels on top of each other.
 *
 * `max` is the TOP tick rather than the data maximum, so the top gridline is
 * never below the highest point of the series.
 */
function yAxis(dataMax: number, target = 4): { ticks: number[]; max: number } {
  const max = Math.max(1, dataMax);
  const rough = max / target;
  const mag = 10 ** Math.floor(Math.log10(rough));
  const norm = rough / mag;
  const step = Math.max(1, Math.round((norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag));
  const ticks: number[] = [];
  for (let v = 0; v < max; v += step) ticks.push(v);
  ticks.push((ticks.length ? ticks[ticks.length - 1] : 0) + step);
  return { ticks, max: ticks[ticks.length - 1] };
}

/**
 * Multi-series LINE chart of SALE ORDERS per channel.
 *
 * Replaces the previous single-series bar chart on the same panel. The time
 * buckets are exactly whatever the API returned for the selected period
 * (day / week / month), so there is no second date-bucketing implementation.
 *
 * Deliberate choices:
 *  * one point per API bucket per channel, INCLUDING ZERO — a channel with no
 *    sales in a bucket is plotted at 0 rather than skipped, which keeps the
 *    three lines stable and comparable;
 *  * a zero baseline and a single shared Y scale, so the lines are honestly
 *    comparable with one another;
 *  * straight segments between points (no smoothing), because a curve would
 *    imply intermediate values the data does not contain;
 *  * a screen-reader table carries the same numbers, so the data is available
 *    without colour, hover or sight.
 */
export function SalesChart({
  points,
  grouping,
}: {
  points: SalesPoint[];
  grouping: 'day' | 'week' | 'month';
}) {
  const [hover, setHover] = useState<number | null>(null);

  if (points.length === 0) {
    return <PanelEmpty title="Немає продажів за вибраний період" />;
  }

  const { ticks: yTicks, max } = yAxis(salesSeriesMax(points));
  const slot = PLOT_W / Math.max(points.length, 1);
  // A single bucket sits mid-plot rather than on the left axis.
  const x = (i: number) => (points.length === 1 ? PAD_L + PLOT_W / 2 : PAD_L + i * slot);
  const y = (v: number) => PAD_T + PLOT_H - (v / max) * PLOT_H;

  return (
    <div>
      {/* Legend: dash swatch + name, readable without colour. */}
      <ul className="flex flex-wrap items-center gap-x-4 gap-y-1 mb-3">
        {SALES_CHANNEL_KEYS.map((key) => (
          <li key={key} className="flex items-center gap-1.5 text-xs text-gray-700">
            <svg width="22" height="8" aria-hidden>
              <line
                x1="1" y1="4" x2="21" y2="4"
                stroke={CHANNEL_STYLES[key].stroke}
                strokeWidth="2"
                strokeDasharray={CHANNEL_STYLES[key].dash}
              />
            </svg>
            <span>{SALES_CHANNEL_LABELS[key]}</span>
          </li>
        ))}
      </ul>

      <svg
        viewBox={`0 0 ${VB_W} ${VB_H}`}
        className="w-full h-auto"
        role="img"
        aria-label="Кількість продажів за каналами за вибраний період"
      >
        {/* Gridlines + Y axis (order count). */}
        {yTicks.map((t) => (
          <g key={t}>
            <line x1={PAD_L} y1={y(t)} x2={VB_W - PAD_R} y2={y(t)} stroke="#e5e7eb" strokeWidth="1" />
            <text x={PAD_L - 6} y={y(t) + 3} textAnchor="end" fontSize="9" fill="#6b7280">
              {formatCount(t)}
            </text>
          </g>
        ))}

        {hover !== null && (
          <line
            x1={x(hover)} y1={PAD_T} x2={x(hover)} y2={PAD_T + PLOT_H}
            stroke="#9ca3af" strokeWidth="1" strokeDasharray="3 3"
          />
        )}

        {/* One polyline per channel, over EVERY bucket. */}
        {SALES_CHANNEL_KEYS.map((key) => {
          const style = CHANNEL_STYLES[key];
          const d = points
            .map((p, i) => `${i === 0 ? 'M' : 'L'} ${x(i)} ${y(salesSeriesValue(p, key))}`)
            .join(' ');
          return (
            <path
              key={key}
              d={d}
              fill="none"
              stroke={style.stroke}
              strokeWidth="2"
              strokeDasharray={style.dash}
              strokeLinejoin="round"
              strokeLinecap="round"
            />
          );
        })}

        {/* Invisible per-bucket hover targets. */}
        {points.map((p, i) => (
          <rect
            key={p.date}
            x={x(i) - slot / 2}
            y={PAD_T}
            width={slot}
            height={PLOT_H}
            fill="transparent"
            onMouseEnter={() => setHover(i)}
            onMouseLeave={() => setHover(null)}
          />
        ))}

        {/* X axis: first / middle / last only, to avoid label overlap. */}
        {[0, Math.floor((points.length - 1) / 2), points.length - 1]
          .filter((v, i, a) => a.indexOf(v) === i)
          .map((i) => (
            <text
              key={`x${i}`}
              x={x(i)}
              y={VB_H - PAD_B + 16}
              textAnchor={i === 0 ? 'start' : i === points.length - 1 ? 'end' : 'middle'}
              fontSize="9"
              fill="#6b7280"
            >
              {formatBucketDate(points[i].date, grouping)}
            </text>
          ))}
      </svg>

      {/* Bucket detail on hover. */}
      <div className="mt-2 min-h-[2rem] text-xs text-gray-700" role="status" aria-live="polite">
        {hover !== null ? (
          <span>
            <strong>{formatBucketDate(points[hover].date, grouping)}:</strong>{' '}
            {SALES_CHANNEL_KEYS.map((k) => (
              <span key={k} className="mr-3">
                {SALES_CHANNEL_LABELS[k]}: {formatCount(salesSeriesValue(points[hover], k))}
              </span>
            ))}
          </span>
        ) : (
          <span className="text-gray-400">
            Наведіть курсор на період, щоб побачити значення.
          </span>
        )}
      </div>

      {/* Non-visual equivalent of the chart. */}
      <table className="sr-only">
        <caption>Кількість продажів за каналами</caption>
        <thead>
          <tr>
            <th scope="col">Період</th>
            {SALES_CHANNEL_KEYS.map((k) => (
              <th scope="col" key={k}>{SALES_CHANNEL_LABELS[k]}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {points.map((p) => (
            <tr key={p.date}>
              <th scope="row">{p.date}</th>
              {SALES_CHANNEL_KEYS.map((k) => (
                <td key={k}>{salesSeriesValue(p, k)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Horizontal bar list — channels, acquisition, top products          */
/* ------------------------------------------------------------------ */

export type BarRow = {
  key: string;
  label: string;
  /** Text shown at the right of the row, e.g. "₴24 500". */
  valueText: string;
  /** The number the bar length represents. */
  magnitude: number;
  /** Text form of `magnitude`, used for the accessible name. */
  magnitudeText: string;
  /** Optional trailing element, e.g. a share percentage. */
  trailing?: React.ReactNode;
};

/**
 * Horizontal bar list — deliberately NOT a donut.
 *
 * A donut makes small slices unreadable, needs a legend to decode, and depends
 * on colour alone. Here the API already supplies the ordering, the label is
 * always visible and the value is printed as text, so nothing relies on colour.
 */
export function BarList({ rows, emptyTitle }: { rows: BarRow[]; emptyTitle: string }) {
  const [hover, setHover] = React.useState<string | null>(null);
  const widths = barWidths(rows.map((r) => r.magnitude));

  if (rows.length === 0) return <PanelEmpty title={emptyTitle} />;

  return (
    <ul className="space-y-2">
      {rows.map((r, i) => (
        <li key={r.key} onMouseEnter={() => setHover(r.key)} onMouseLeave={() => setHover(null)}>
          <div className="flex items-baseline justify-between gap-2 text-xs">
            <span className="text-gray-700 font-medium truncate">{r.label}</span>
            <span className="text-gray-900 tabular-nums whitespace-nowrap">
              {r.valueText}
              {r.trailing != null && <span className="text-gray-400 ml-1.5">{r.trailing}</span>}
            </span>
          </div>
          <div className="mt-1 h-2 rounded bg-gray-100 overflow-hidden">
            <div
              className={`h-full rounded transition-all ${hover === r.key ? 'bg-blue-600' : 'bg-blue-400'}`}
              style={{ width: `${widths[i]}%` }}
            />
          </div>
          <span className="sr-only">{describeRow(r.label, [r.magnitudeText])}</span>
        </li>
      ))}
    </ul>
  );
}

/* ------------------------------------------------------------------ */
/* Filter bar                                                          */
/* ------------------------------------------------------------------ */

export function FilterBar({
  period,
  channel,
  onPeriod,
  onChannel,
  children,
}: {
  period: PeriodPreset;
  channel: ChannelFilter;
  onPeriod: (p: PeriodPreset) => void;
  onChannel: (c: ChannelFilter) => void;
  /** Refresh button and friends, rendered at the end of the row. */
  children?: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end gap-3 mb-4">
      <label className="flex flex-col gap-1">
        <span className="text-xs font-medium text-gray-600">Період</span>
        <Select
          value={period}
          onChange={(e) => onPeriod(e.target.value as PeriodPreset)}
          aria-label="Період"
          className="min-w-[150px]"
        >
          {PERIOD_PRESETS.map((p) => (
            <option key={p} value={p}>
              {PERIOD_LABELS[p]}
            </option>
          ))}
        </Select>
      </label>

      <label className="flex flex-col gap-1">
        <span className="text-xs font-medium text-gray-600">Канал</span>
        <Select
          value={channel}
          onChange={(e) => onChannel(e.target.value as ChannelFilter)}
          aria-label="Канал продажів"
          className="min-w-[150px]"
        >
          <option value="">Усі канали</option>
          {ANALYTICS_CHANNELS.map((c) => (
            <option key={c} value={c}>
              {CHANNEL_LABELS[c]}
            </option>
          ))}
        </Select>
      </label>

      {children && <div className="flex items-center gap-2 ml-auto">{children}</div>}
    </div>
  );
}
