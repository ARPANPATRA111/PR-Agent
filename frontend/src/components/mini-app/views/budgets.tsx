'use client';

import { Trash2 } from 'lucide-react';
import { type FormEvent, useState } from 'react';

import { fetchAPI } from '@/lib/utils';
import { useApiResource } from '@/lib/use-api-resource';
import type { BudgetProgress } from '@/lib/public-types';
import { haptic } from '@/lib/telegram';
import { BudgetMeter, wholeMoney } from '../charts';
import {
  buttonClassName,
  ErrorState,
  FormField,
  inputClassName,
  LoadingState,
} from '../screen-kit';
import { Card, MutationError } from './shared';

/** Monthly category budgets; the bot warns at 80% and 100%. */
export function BudgetsPanel({ defaultCurrency = 'INR' }: { defaultCurrency?: string }) {
  const resource = useApiResource(
    () => fetchAPI<BudgetProgress[]>('/api/v2/budgets'),
    'budgets',
  );
  const [category, setCategory] = useState('');
  const [amount, setAmount] = useState('');
  const [currency, setCurrency] = useState(defaultCurrency);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setSaving(true);
    try {
      await fetchAPI('/api/v2/budgets', {
        method: 'PUT',
        body: JSON.stringify({ category, amount, currency }),
      });
      haptic('success');
      setCategory('');
      setAmount('');
      await resource.reload();
    } catch (saveError) {
      haptic('error');
      setError(
        saveError instanceof Error ? saveError.message : 'Unable to save budget.',
      );
    } finally {
      setSaving(false);
    }
  }

  async function remove(budget: BudgetProgress) {
    if (!window.confirm(`Remove the ${budget.category} budget?`)) return;
    await fetchAPI(`/api/v2/budgets/${budget.id}`, { method: 'DELETE' });
    haptic('success');
    await resource.reload();
  }

  return (
    <Card className="space-y-4">
      <div>
        <h2 className="font-semibold">Monthly budgets</h2>
        <p className="text-sm text-muted-foreground">
          I warn you in the chat when a category reaches 80% and 100%.
        </p>
      </div>
      {resource.loading && !resource.data ? (
        <LoadingState label="Loading budgets" />
      ) : null}
      {resource.error ? (
        <ErrorState message={resource.error} retry={resource.reload} />
      ) : null}
      {resource.data?.length ? (
        <ul className="space-y-4">
          {resource.data.map((budget) => (
            <li key={budget.id} className="flex items-start gap-3">
              <div className="min-w-0 flex-1">
                <BudgetMeter
                  category={budget.category}
                  percent={budget.percent}
                  spent={wholeMoney(budget.spent_minor, budget.currency)}
                  limit={wholeMoney(budget.limit_minor, budget.currency)}
                />
              </div>
              <button
                type="button"
                onClick={() => void remove(budget)}
                aria-label={`Remove ${budget.category} budget`}
                className="mt-0.5 rounded-lg p-2 text-muted-foreground hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <Trash2 className="h-4 w-4" aria-hidden />
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      <form onSubmit={save} className="grid grid-cols-[1fr_7rem_5rem] items-end gap-2">
        <FormField label="Category" htmlFor="budget-category">
          <input
            id="budget-category"
            className={inputClassName}
            value={category}
            onChange={(event) => setCategory(event.target.value)}
            placeholder="food"
            maxLength={64}
            required
          />
        </FormField>
        <FormField label="Per month" htmlFor="budget-amount">
          <input
            id="budget-amount"
            className={inputClassName}
            value={amount}
            onChange={(event) => setAmount(event.target.value)}
            inputMode="decimal"
            placeholder="3000"
            required
          />
        </FormField>
        <FormField label="Currency" htmlFor="budget-currency">
          <input
            id="budget-currency"
            className={inputClassName}
            value={currency}
            onChange={(event) => setCurrency(event.target.value.toUpperCase())}
            maxLength={3}
            required
          />
        </FormField>
        <button
          type="submit"
          disabled={saving}
          className={`${buttonClassName} col-span-3`}
        >
          {saving ? 'Saving…' : 'Save budget'}
        </button>
      </form>
      <MutationError message={error} />
    </Card>
  );
}
