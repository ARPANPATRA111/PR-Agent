'use client';

import { AlertTriangle, CheckCircle2, OctagonAlert } from 'lucide-react';
import { useState } from 'react';

/**
 * Small, dependency-free SVG/HTML charts for the dashboard.
 *
 * Every chart here is a single series, so marks use the app's primary hue and
 * no legend; text stays in text tokens. Columns are at most 24px thick with a
 * 4px rounded data end and a square baseline. Tapping or focusing a column
 * shows its value; each chart also offers a table view.
 */

export function wholeMoney(amountMinor: number, currency: string): string {
  try {
    const digits =
      new Intl.NumberFormat('en', { style: 'currency', currency }).resolvedOptions()
        .maximumFractionDigits ?? 2;
    return new Intl.NumberFormat(undefined, {
      style: 'currency',
      currency,
      maximumFractionDigits: 0,
    }).format(amountMinor / 10 ** digits);
  } catch {
    return `${amountMinor}`;
  }
}

export function shortDay(isoDate: string): string {
  const date = new Date(`${isoDate}T12:00:00`);
  return date.toLocaleDateString(undefined, {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
  });
}

const NICE_STEPS = [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];

/** Round up to a clean axis value close enough that bars use the height. */
export function niceCeiling(value: number): number {
  if (value <= 0) return 1;
  const power = 10 ** Math.floor(Math.log10(value));
  const scaled = value / power;
  const step = NICE_STEPS.find((candidate) => scaled <= candidate + 1e-9) ?? 10;
  return Math.round(step * power * 1e6) / 1e6;
}

interface ColumnDatum {
  key: string;
  label: string;
  value: number;
}

export function ColumnChart({
  title,
  data,
  format,
  reference,
  emptyText,
}: {
  title: string;
  data: ColumnDatum[];
  format: (value: number) => string;
  reference?: { value: number; label: string } | null;
  emptyText: string;
}) {
  const [active, setActive] = useState(data.length - 1);
  const max = Math.max(...data.map((item) => item.value), reference?.value ?? 0);
  const ceiling = niceCeiling(max);
  const width = 320;
  const height = 112;
  const slot = width / Math.max(data.length, 1);
  // At most ~24px on screen: the figure is capped at max-w-sm (384px).
  const thickness = Math.min(20, slot - 2);
  const scale = (value: number) => (value / ceiling) * (height - 1);
  const current = data[active] ?? data[data.length - 1];

  if (!data.length || max <= 0) {
    return <p className="text-sm text-muted-foreground">{emptyText}</p>;
  }

  return (
    <figure className="max-w-sm space-y-2">
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="text-muted-foreground">{current ? current.label : ''}</span>
        <span className="font-semibold tabular-nums" aria-live="polite">
          {current ? format(current.value) : ''}
        </span>
      </div>
      <div className="relative pt-4">
        <span className="absolute left-0 top-0 text-[0.65rem] text-muted-foreground">
          {format(ceiling)}
        </span>
        <div className="relative">
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="h-auto w-full overflow-visible"
          role="img"
          aria-label={title}
        >
          <line
            x1={0}
            x2={width}
            y1={0.5}
            y2={0.5}
            className="stroke-border"
            strokeWidth={1}
          />
          <line
            x1={0}
            x2={width}
            y1={height - 0.5}
            y2={height - 0.5}
            className="stroke-border"
            strokeWidth={1}
          />
          {reference && reference.value > 0 ? (
            <line
              x1={0}
              x2={width}
              y1={height - scale(reference.value)}
              y2={height - scale(reference.value)}
              className="stroke-muted-foreground/60"
              strokeWidth={1}
            />
          ) : null}
          {data.map((item, index) => {
            const barHeight = scale(item.value);
            const x = index * slot + (slot - thickness) / 2;
            const y = height - barHeight;
            const radius = Math.min(4, barHeight / 2, thickness / 2);
            const path =
              barHeight > 0
                ? `M${x},${height} V${y + radius} Q${x},${y} ${x + radius},${y} ` +
                  `H${x + thickness - radius} Q${x + thickness},${y} ` +
                  `${x + thickness},${y + radius} V${height} Z`
                : '';
            return (
              <g
                key={item.key}
                tabIndex={0}
                role="button"
                aria-label={`${item.label}: ${format(item.value)}`}
                onMouseEnter={() => setActive(index)}
                onFocus={() => setActive(index)}
                onClick={() => setActive(index)}
                className="cursor-pointer outline-none"
              >
                <rect
                  x={index * slot}
                  y={0}
                  width={slot}
                  height={height}
                  fill="transparent"
                />
                {path ? (
                  <path
                    d={path}
                    className={`fill-primary transition-opacity ${
                      index === active ? 'opacity-100' : 'opacity-60'
                    }`}
                  />
                ) : null}
              </g>
            );
          })}
        </svg>
        {reference && reference.value > 0 ? (
          <span
            className="absolute right-0 text-[0.65rem] text-muted-foreground"
            style={{
              top: `calc(${((height - scale(reference.value)) / height) * 100}% - 1rem)`,
            }}
          >
            {reference.label}
          </span>
        ) : null}
        </div>
      </div>
      <div className="flex justify-between text-[0.65rem] text-muted-foreground">
        <span>{data[0]?.label}</span>
        <span>{data[data.length - 1]?.label}</span>
      </div>
      <details className="text-xs">
        <summary className="cursor-pointer text-muted-foreground">
          View as table
        </summary>
        <table className="mt-2 w-full text-left">
          <caption className="sr-only">{title}</caption>
          <tbody>
            {data.map((item) => (
              <tr key={item.key} className="border-t">
                <th scope="row" className="py-1 font-normal">
                  {item.label}
                </th>
                <td className="py-1 text-right tabular-nums">{format(item.value)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}

export function BarList({
  rows,
  format,
}: {
  rows: Array<{ label: string; value: number }>;
  format: (value: number) => string;
}) {
  const max = Math.max(...rows.map((row) => row.value), 1);
  return (
    <ul className="space-y-2">
      {rows.map((row) => (
        <li key={row.label} className="space-y-1">
          <div className="flex items-baseline justify-between gap-3 text-sm">
            <span className="truncate capitalize">{row.label}</span>
            <span className="shrink-0 tabular-nums text-muted-foreground">
              {format(row.value)}
            </span>
          </div>
          <div className="h-2.5 w-full">
            <div
              className="h-full rounded-r bg-primary"
              style={{ width: `${Math.max(2, (row.value / max) * 100)}%` }}
            />
          </div>
        </li>
      ))}
    </ul>
  );
}

const STATUS = {
  good: { color: '#0aac23', label: 'On track', Icon: CheckCircle2 },
  warning: { color: '#fbb315', label: 'Near limit', Icon: AlertTriangle },
  critical: { color: '#dc3c3d', label: 'Over budget', Icon: OctagonAlert },
} as const;

export function budgetStatus(percent: number): keyof typeof STATUS {
  if (percent >= 100) return 'critical';
  if (percent >= 80) return 'warning';
  return 'good';
}

/** Budget usage: the status colour always travels with an icon and a word. */
export function BudgetMeter({
  category,
  spent,
  limit,
  percent,
}: {
  category: string;
  spent: string;
  limit: string;
  percent: number;
}) {
  const status = STATUS[budgetStatus(percent)];
  const Icon = status.Icon;
  return (
    <div className="space-y-1.5">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="truncate font-medium capitalize">{category}</span>
        <span className="shrink-0 tabular-nums">{percent}%</span>
      </div>
      <div
        className="h-2.5 w-full rounded bg-muted"
        role="meter"
        aria-label={`${category} budget used`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.min(percent, 100)}
      >
        <div
          className="h-full rounded-r"
          style={{
            width: `${Math.max(2, Math.min(percent, 100))}%`,
            backgroundColor: status.color,
          }}
        />
      </div>
      <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Icon className="h-3.5 w-3.5" style={{ color: status.color }} aria-hidden />
        <span>{status.label}</span>
        <span aria-hidden>·</span>
        <span className="tabular-nums">
          {spent} of {limit}
        </span>
      </p>
    </div>
  );
}
