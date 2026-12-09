'use client';

import { Edit3, Plus, Trash2 } from 'lucide-react';
import { type FormEvent, useState } from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { fetchAPI } from '@/lib/utils';
import { useApiResource } from '@/lib/use-api-resource';
import type { LedgerEntry, LedgerSummary } from '@/lib/public-types';
import {
  buttonClassName,
  destructiveButtonClassName,
  FormField,
  inputClassName,
  ScreenHeading,
  secondaryButtonClassName,
} from '../screen-kit';
import {
  localTimezone,
  localDate,
  idempotencyKey,
  Card,
  MutationError,
  moneyValue,
  currencyFractionDigits,
  ledgerCategoryClass,
  ResourceList,
} from './shared';
import { BudgetsPanel } from './budgets';

export function MoneyScreen() {
  const [rangeMode, setRangeMode] = useState<'all' | 'month'>('all');
  const [selectedMonth, setSelectedMonth] = useState(localDate().slice(0, 7));
  const [year, month] = selectedMonth.split('-').map(Number);
  const monthStart = `${selectedMonth}-01`;
  const monthEnd = localDate(new Date(year, month, 0));
  const resource = useApiResource(async () => {
    const rangeQuery = rangeMode === 'month'
      ? `start_date=${monthStart}&end_date=${monthEnd}&`
      : '';
    const [entries, totals] = await Promise.all([
      fetchAPI<LedgerEntry[]>(
        `/api/v2/ledger?${rangeQuery}limit=100`,
      ),
      fetchAPI<LedgerSummary[]>(
        `/api/v2/ledger/summary${rangeMode === 'month' ? `?start_date=${monthStart}&end_date=${monthEnd}` : ''}`,
      ),
    ]);
    return { entries, totals };
  }, `${rangeMode}:${selectedMonth}`);
  const [direction, setDirection] =
    useState<LedgerEntry['direction']>('expense');
  const [amount, setAmount] = useState('');
  const [currency, setCurrency] = useState('INR');
  const [description, setDescription] = useState('');
  const [category, setCategory] = useState('');
  const [editing, setEditing] = useState<LedgerEntry | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const allowedFractionDigits = currencyFractionDigits(currency);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    const enteredFractionDigits = amount.includes('.')
      ? amount.split('.')[1].length
      : 0;
    if (allowedFractionDigits === null) {
      setError('Enter a valid three-letter currency code, such as INR.');
      return;
    }
    if (enteredFractionDigits > allowedFractionDigits) {
      setError(
        `${currency} supports at most ${allowedFractionDigits} decimal place${
          allowedFractionDigits === 1 ? '' : 's'
        }.`,
      );
      return;
    }
    setSaving(true);
    try {
      if (editing) {
        await fetchAPI(`/api/v2/ledger/${editing.id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            version: editing.version,
            amount,
            currency,
            description,
            category: category || null,
          }),
        });
      } else {
        await fetchAPI('/api/v2/ledger', {
          method: 'POST',
          body: JSON.stringify({
            direction,
            amount,
            currency,
            description,
            category: category || null,
            timezone: localTimezone,
            capture_source: 'mini_app',
            idempotency_key: idempotencyKey('ledger'),
          }),
        });
      }
      setAmount('');
      setDescription('');
      setCategory('');
      setEditing(null);
      setDialogOpen(false);
      await resource.reload();
    } catch (mutationError) {
      setError(
        mutationError instanceof Error
          ? mutationError.message
          : 'Unable to save transaction.',
      );
    } finally {
      setSaving(false);
    }
  }

  async function remove(record: LedgerEntry) {
    if (!window.confirm('Delete this transaction permanently?')) return;
    await fetchAPI(`/api/v2/ledger/${record.id}`, { method: 'DELETE' });
    await resource.reload();
  }

  return (
    <>
      <ScreenHeading
        title="Money"
        description="Monthly income, spending, and cash-flow analytics."
        action={
          <button
            type="button"
            className={buttonClassName}
            onClick={() => {
              setEditing(null);
              setAmount('');
              setDescription('');
              setCategory('');
              setDialogOpen(true);
            }}
          >
            <Plus className="mr-2 h-4 w-4" aria-hidden />
            Add
          </button>
        }
      />
      <div className="mb-4">
        <BudgetsPanel />
      </div>
      <div className="mb-4 rounded-xl border bg-card p-3">
        <div className="grid grid-cols-2 gap-2" role="group" aria-label="Money history range">
          <button
            type="button"
            className={rangeMode === 'all' ? buttonClassName : secondaryButtonClassName}
            onClick={() => setRangeMode('all')}
          >
            All activity
          </button>
          <button
            type="button"
            className={rangeMode === 'month' ? buttonClassName : secondaryButtonClassName}
            onClick={() => setRangeMode('month')}
          >
            One month
          </button>
        </div>
        {rangeMode === 'month' ? (
          <label className="mt-3 flex items-center justify-between gap-3 text-sm">
            <span className="font-medium">Reporting month</span>
            <input
              type="month"
              aria-label="Reporting month"
              value={selectedMonth}
              onChange={(event) => setSelectedMonth(event.target.value)}
              className="min-h-11 rounded-lg border bg-background px-3 text-sm"
            />
          </label>
        ) : (
          <p className="mt-3 text-xs text-muted-foreground">
            Showing your latest 100 transactions across all dates.
          </p>
        )}
      </div>
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>{editing ? 'Edit transaction' : 'Add transaction'}</DialogTitle>
            <DialogDescription>
              Record a private income or expense entry. No bank is connected.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={submit} className="grid gap-3 sm:grid-cols-2">
            <FormField label="Type" htmlFor="money-direction">
              <select
                id="money-direction"
                value={direction}
                onChange={(event) =>
                  setDirection(event.target.value as LedgerEntry['direction'])
                }
                className={inputClassName}
                disabled={Boolean(editing)}
              >
                <option value="expense">Expense</option>
                <option value="income">Income</option>
              </select>
            </FormField>
            <FormField label="Amount" htmlFor="money-amount">
              <input id="money-amount" type="number" min={allowedFractionDigits === 0 ? '1' : `0.${'0'.repeat(Math.max((allowedFractionDigits || 2) - 1, 0))}1`} step={allowedFractionDigits === 0 ? '1' : `0.${'0'.repeat(Math.max((allowedFractionDigits || 2) - 1, 0))}1`} required value={amount} onChange={(event) => setAmount(event.target.value)} className={inputClassName} />
            </FormField>
            <FormField label="Currency" htmlFor="money-currency">
              <input id="money-currency" required minLength={3} maxLength={3} value={currency} onChange={(event) => setCurrency(event.target.value.toUpperCase())} className={inputClassName} />
            </FormField>
            <FormField label="Description" htmlFor="money-description">
              <input id="money-description" required maxLength={5_000} value={description} onChange={(event) => setDescription(event.target.value)} className={inputClassName} />
            </FormField>
            <FormField label="Category (optional)" htmlFor="money-category">
              <input id="money-category" maxLength={64} value={category} onChange={(event) => setCategory(event.target.value)} className={inputClassName} placeholder="Food, travel, bills" />
            </FormField>
            <div className="sm:col-span-2">
              <MutationError message={error} />
              <button type="submit" disabled={saving} className={`${buttonClassName} mt-2 w-full`}>
                {saving ? 'Savingâ€¦' : editing ? 'Save transaction' : 'Add transaction'}
              </button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
      {resource.data?.totals.length ? (
        <div className="mb-5 grid gap-3 sm:grid-cols-2">
          {resource.data.totals.map((total) => (
            <Card key={total.currency}>
              <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{total.currency} {rangeMode === 'month' ? 'monthly' : 'all-time'} flow</p>
              <div className="mt-3 grid grid-cols-3 gap-2 text-center">
                <div><p className="text-xs text-muted-foreground">Income</p><p className="font-semibold text-emerald-600">{moneyValue(total.income_minor, total.currency)}</p></div>
                <div><p className="text-xs text-muted-foreground">Spent</p><p className="font-semibold text-destructive">{moneyValue(total.expense_minor, total.currency)}</p></div>
                <div><p className="text-xs text-muted-foreground">Net</p><p className="font-semibold">{moneyValue(total.income_minor - total.expense_minor, total.currency)}</p></div>
              </div>
            </Card>
          ))}
        </div>
      ) : null}
      <ResourceList
        resource={{
          ...resource,
          data: resource.data?.entries || null,
        }}
        emptyLabel="No transactions yet."
      >
        {(resource.data?.entries || []).map((record) => (
          <Card
            key={record.id}
            className={
              record.direction === 'income'
                ? 'border-emerald-500/40 bg-emerald-500/5'
                : 'border-red-500/40 bg-red-500/5'
            }
          >
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <h2 className="break-words font-semibold">
                  {record.description}
                </h2>
                <p
                  className={`text-sm font-medium ${
                    record.direction === 'income'
                      ? 'text-emerald-700 dark:text-emerald-400'
                      : 'text-red-700 dark:text-red-400'
                  }`}
                >
                  {record.direction === 'income' ? 'Income' : 'Expense'} · {record.user_local_date}
                </p>
                <span className={`mt-2 inline-flex rounded-full px-2.5 py-1 text-xs font-semibold ${ledgerCategoryClass(record.category)}`}>
                  {record.category || 'Uncategorized'}
                </span>
              </div>
              <p
                className={`shrink-0 font-semibold ${
                  record.direction === 'income'
                    ? 'text-emerald-600 dark:text-emerald-400'
                    : 'text-red-600 dark:text-red-400'
                }`}
              >
                {moneyValue(record.amount_minor, record.currency)}
              </p>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className={secondaryButtonClassName}
                onClick={() => {
                  const digits =
                    new Intl.NumberFormat('en', {
                      style: 'currency',
                      currency: record.currency,
                    }).resolvedOptions().maximumFractionDigits ?? 2;
                  setEditing(record);
                  setDirection(record.direction);
                  setAmount(
                    String(record.amount_minor / 10 ** digits),
                  );
                  setCurrency(record.currency);
                  setDescription(record.description);
                  setCategory(record.category || '');
                  setDialogOpen(true);
                }}
              >
                <Edit3 className="mr-2 h-4 w-4" aria-hidden />
                Edit
              </button>
              <button
                type="button"
                className={destructiveButtonClassName}
                onClick={() => void remove(record)}
                aria-label={`Delete ${record.direction} ${record.description}`}
              >
                <Trash2 className="mr-2 h-4 w-4" aria-hidden />
                Delete
              </button>
            </div>
          </Card>
        ))}
      </ResourceList>
    </>
  );
}
