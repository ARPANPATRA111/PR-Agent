'use client';

import { Edit3, Trash2 } from 'lucide-react';
import { type ReactNode } from 'react';
import {
  buttonClassName,
  destructiveButtonClassName,
  EmptyState,
  ErrorState,
  LoadingState,
  secondaryButtonClassName,
} from '../screen-kit';

export const timezoneAliases: Record<string, string> = {
  'Asia/Calcutta': 'Asia/Kolkata',
};

export const reportedTimezone =
  Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

export const localTimezone = timezoneAliases[reportedTimezone] || reportedTimezone;

export function localDate(date = new Date()): string {
  const offset = date.getTimezoneOffset();
  return new Date(date.getTime() - offset * 60_000)
    .toISOString()
    .slice(0, 10);
}

export function localDateTimeValue(isoValue: string | null): string {
  if (!isoValue) return '';
  const date = new Date(isoValue);
  const offset = date.getTimezoneOffset();
  return new Date(date.getTime() - offset * 60_000)
    .toISOString()
    .slice(0, 16);
}

export function idempotencyKey(prefix: string): string {
  return `${prefix}:${crypto.randomUUID()}`;
}

export function parseTags(value: string): string[] {
  return [...new Set(value.split(',').map((tag) => tag.trim().toLowerCase()).filter(Boolean))].slice(0, 20);
}

export function formatDecimal(value: string): string {
  return value.includes('.') ? value.replace(/\.?0+$/, '') : value;
}

export type HistoryRangeMode = 'all' | 'day' | 'week' | 'month';

export function historyDateRange(
  mode: HistoryRangeMode,
  selectedDate: string,
  selectedMonth: string,
): { startDate: string; endDate: string } | null {
  if (mode === 'all') return null;
  if (mode === 'day') return { startDate: selectedDate, endDate: selectedDate };
  if (mode === 'month') {
    const [year, month] = selectedMonth.split('-').map(Number);
    return {
      startDate: `${selectedMonth}-01`,
      endDate: localDate(new Date(year, month, 0)),
    };
  }
  const anchor = new Date(`${selectedDate}T12:00:00`);
  const monday = new Date(anchor);
  monday.setDate(anchor.getDate() - ((anchor.getDay() + 6) % 7));
  const sunday = new Date(monday);
  sunday.setDate(monday.getDate() + 6);
  return { startDate: localDate(monday), endDate: localDate(sunday) };
}

export function HistoryRangePicker({
  label,
  mode,
  onModeChange,
  selectedDate,
  onDateChange,
  selectedMonth,
  onMonthChange,
}: {
  label: string;
  mode: HistoryRangeMode;
  onModeChange: (mode: HistoryRangeMode) => void;
  selectedDate: string;
  onDateChange: (value: string) => void;
  selectedMonth: string;
  onMonthChange: (value: string) => void;
}) {
  return (
    <div className="mb-4 rounded-xl border bg-card p-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="group" aria-label={`${label} history range`}>
        {([
          ['all', 'All'],
          ['day', 'Day'],
          ['week', 'Week'],
          ['month', 'Month'],
        ] as const).map(([value, text]) => (
          <button
            key={value}
            type="button"
            className={mode === value ? buttonClassName : secondaryButtonClassName}
            onClick={() => onModeChange(value)}
          >
            {text}
          </button>
        ))}
      </div>
      {mode === 'day' || mode === 'week' ? (
        <label className="mt-3 flex items-center justify-between gap-3 text-sm">
          <span className="font-medium">{mode === 'day' ? 'Day' : 'Week containing'}</span>
          <input
            type="date"
            aria-label={`${label} reporting date`}
            value={selectedDate}
            onChange={(event) => onDateChange(event.target.value)}
            className="min-h-11 rounded-lg border bg-background px-3 text-sm"
          />
        </label>
      ) : null}
      {mode === 'month' ? (
        <label className="mt-3 flex items-center justify-between gap-3 text-sm">
          <span className="font-medium">Month</span>
          <input
            type="month"
            aria-label={`${label} reporting month`}
            value={selectedMonth}
            onChange={(event) => onMonthChange(event.target.value)}
            className="min-h-11 rounded-lg border bg-background px-3 text-sm"
          />
        </label>
      ) : null}
    </div>
  );
}

export function Card({
  children,
  className = '',
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <article className={`rounded-xl border bg-card p-4 shadow-sm ${className}`}>
      {children}
    </article>
  );
}

export function MutationError({ message }: { message: string | null }) {
  return message ? (
    <p className="text-sm text-destructive" role="alert">
      {message}
    </p>
  ) : null;
}

export function Metric({ label, value }: { label: string; value: string }) {
  return (
    <Card>
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="mt-1 break-words text-xl font-bold">{value}</p>
    </Card>
  );
}

export function moneyValue(amountMinor: number, currency: string): string {
  try {
    const digits = new Intl.NumberFormat('en', {
      style: 'currency',
      currency,
    }).resolvedOptions().maximumFractionDigits ?? 2;
    return new Intl.NumberFormat(undefined, {
      style: 'currency',
      currency,
    }).format(amountMinor / 10 ** digits);
  } catch {
    return `${amountMinor} ${currency} minor units`;
  }
}

export function currencyFractionDigits(currency: string): number | null {
  try {
    return new Intl.NumberFormat('en', {
      style: 'currency',
      currency,
    }).resolvedOptions().maximumFractionDigits ?? null;
  } catch {
    return null;
  }
}

export function ledgerCategoryClass(category: string | null): string {
  const palette = [
    'bg-violet-500/10 text-violet-700 dark:text-violet-300',
    'bg-blue-500/10 text-blue-700 dark:text-blue-300',
    'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
    'bg-amber-500/10 text-amber-700 dark:text-amber-300',
    'bg-rose-500/10 text-rose-700 dark:text-rose-300',
    'bg-cyan-500/10 text-cyan-700 dark:text-cyan-300',
  ];
  const normalized = (category || 'uncategorized').toLowerCase();
  const hash = [...normalized].reduce(
    (total, character) => total + character.charCodeAt(0),
    0,
  );
  return palette[hash % palette.length];
}

export function ResourceList<T>({
  resource,
  emptyLabel,
  children,
}: {
  resource: {
    data: T[] | null;
    loading: boolean;
    error: string | null;
    reload: () => Promise<void>;
  };
  emptyLabel: string;
  children: ReactNode;
}) {
  if (resource.loading) return <LoadingState />;
  if (resource.error) {
    return <ErrorState message={resource.error} retry={resource.reload} />;
  }
  if (!resource.data?.length) {
    return (
      <EmptyState title={emptyLabel} description="Use Add to create your first entry." />
    );
  }
  return <div className="space-y-3">{children}</div>;
}

export function RecordActions({
  onEdit,
  onDelete,
}: {
  onEdit: () => void;
  onDelete: () => void;
}) {
  return (
    <div className="mt-3 flex flex-wrap gap-2">
      <button type="button" onClick={onEdit} className={secondaryButtonClassName}>
        <Edit3 className="mr-2 h-4 w-4" aria-hidden />
        Edit
      </button>
      <button
        type="button"
        onClick={onDelete}
        className={destructiveButtonClassName}
      >
        <Trash2 className="mr-2 h-4 w-4" aria-hidden />
        Delete
      </button>
    </div>
  );
}
