'use client';

import {
  ChevronLeft,
  ChevronRight,
  Edit3,
  Plus,
  Trash2,
} from 'lucide-react';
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
import type { NutritionItem, NutritionLog, NutritionSummary } from '@/lib/public-types';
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
  Metric,
  ResourceList,
} from './shared';

export function NutritionScreen() {
  const [viewMode, setViewMode] = useState<'history' | 'day'>('history');
  const [selectedDate, setSelectedDate] = useState(localDate());
  const resource = useApiResource(async () => {
    const logsPath = viewMode === 'day'
      ? `/api/v2/nutrition?start_date=${selectedDate}&end_date=${selectedDate}&limit=100`
      : '/api/v2/nutrition?limit=100';
    const [logs, summary] = await Promise.all([
      fetchAPI<NutritionLog[]>(logsPath),
      fetchAPI<NutritionSummary>(
        `/api/v2/nutrition/summary?start_date=${selectedDate}&end_date=${selectedDate}`,
      ),
    ]);
    return { logs, summary };
  }, `${viewMode}:${selectedDate}`);
  const [description, setDescription] = useState('');
  const [mealName, setMealName] = useState('');
  const [editingItem, setEditingItem] = useState<{
    log: NutritionLog;
    item: NutritionItem;
  } | null>(null);
  const [manualLog, setManualLog] = useState<NutritionLog | null>(null);
  const [manualName, setManualName] = useState('');
  const [manualCalories, setManualCalories] = useState('');
  const [manualProtein, setManualProtein] = useState('');
  const [quantity, setQuantity] = useState('');
  const [unit, setUnit] = useState('');
  const [calories, setCalories] = useState('');
  const [protein, setProtein] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  async function create(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      await fetchAPI('/api/v2/nutrition', {
        method: 'POST',
        body: JSON.stringify({
          original_text: description,
          meal_name: mealName || null,
          timezone: localTimezone,
          idempotency_key: idempotencyKey('food'),
        }),
      });
      setDescription('');
      setMealName('');
      setDialogOpen(false);
      await resource.reload();
    } catch (mutationError) {
      setError(
        mutationError instanceof Error
          ? mutationError.message
          : 'Unable to preview food.',
      );
    }
  }

  async function confirm(log: NutritionLog) {
    await fetchAPI(`/api/v2/nutrition/${log.id}/confirm`, {
      method: 'POST',
      body: JSON.stringify({ version: log.version }),
    });
    await resource.reload();
  }

  async function saveItem(event: FormEvent) {
    event.preventDefault();
    if (!editingItem) return;
    await fetchAPI(
      `/api/v2/nutrition/${editingItem.log.id}/items/${editingItem.item.id}`,
      {
        method: 'PATCH',
        body: JSON.stringify({
          version: editingItem.item.version,
          quantity_value: quantity,
          quantity_unit: unit,
          calories,
          protein_grams: protein,
        }),
      },
    );
    setEditingItem(null);
    await resource.reload();
  }

  async function saveManualNutrition(event: FormEvent) {
    event.preventDefault();
    if (!manualLog) return;
    const assumption = 'Calories and protein entered manually by the user.';
    await fetchAPI(`/api/v2/nutrition/${manualLog.id}/manual`, {
      method: 'POST',
      body: JSON.stringify({
        version: manualLog.version,
        items: [
          {
            original_item_text: manualLog.original_text,
            normalized_name: manualName,
            quantity_value: '1',
            quantity_unit: 'serving',
            portion_description: 'User-entered serving',
            estimated_grams: null,
            calories: manualCalories,
            protein_grams: manualProtein,
            carbohydrate_grams: null,
            fat_grams: null,
            visible_assumptions: [assumption],
            confidence: '1',
          },
        ],
        visible_assumptions: [assumption],
      }),
    });
    setManualLog(null);
    setManualName('');
    setManualCalories('');
    setManualProtein('');
    await resource.reload();
  }

  async function remove(log: NutritionLog) {
    if (!window.confirm('Delete this meal permanently?')) return;
    await fetchAPI(`/api/v2/nutrition/${log.id}`, { method: 'DELETE' });
    await resource.reload();
  }

  function moveDay(delta: number) {
    const current = new Date(`${selectedDate}T12:00:00`);
    current.setDate(current.getDate() + delta);
    setSelectedDate(localDate(current));
  }

  return (
    <>
      <ScreenHeading
        title="Nutrition"
        description="Daily meal analytics with editable AI estimates—not medical advice."
        action={
          <button type="button" className={buttonClassName} onClick={() => setDialogOpen(true)}>
            <Plus className="mr-2 h-4 w-4" aria-hidden />
            Add
          </button>
        }
      />
      <div className="mb-4 rounded-xl border bg-card p-3">
        <div className="grid grid-cols-2 gap-2" role="group" aria-label="Nutrition history range">
          <button
            type="button"
            className={viewMode === 'history' ? buttonClassName : secondaryButtonClassName}
            onClick={() => setViewMode('history')}
          >
            Recent meals
          </button>
          <button
            type="button"
            className={viewMode === 'day' ? buttonClassName : secondaryButtonClassName}
            onClick={() => setViewMode('day')}
          >
            One day
          </button>
        </div>
        {viewMode === 'day' ? (
          <div className="mt-3 flex items-center justify-between">
            <button
              type="button"
              onClick={() => moveDay(-1)}
              className={secondaryButtonClassName}
              aria-label="Previous day"
            >
              <ChevronLeft className="h-4 w-4" aria-hidden />
            </button>
            <time dateTime={selectedDate} className="text-sm font-semibold">
              {selectedDate}
            </time>
            <button
              type="button"
              onClick={() => moveDay(1)}
              className={secondaryButtonClassName}
              aria-label="Next day"
            >
              <ChevronRight className="h-4 w-4" aria-hidden />
            </button>
          </div>
        ) : (
          <p className="mt-3 text-xs text-muted-foreground">
            Showing your latest 100 meals across all dates. Choose One day for daily totals.
          </p>
        )}
      </div>
      {resource.data && viewMode === 'day' ? (
        <div className="mb-4 grid grid-cols-2 gap-3">
          <Metric
            label="Approx. calories"
            value={resource.data.summary.total_calories}
          />
          <Metric
            label="Approx. protein"
            value={`${resource.data.summary.total_protein_grams} g`}
          />
        </div>
      ) : null}
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader>
            <DialogTitle>Add a meal</DialogTitle>
            <DialogDescription>
              Describe what you ate naturally. The assistant estimates servings,
              calories, and protein and shows its assumptions for review.
            </DialogDescription>
          </DialogHeader>
          <form onSubmit={create} className="space-y-3">
            <FormField label="Food description" htmlFor="food-description">
              <textarea
                id="food-description"
                required
                rows={4}
                maxLength={10_000}
                value={description}
                onChange={(event) => setDescription(event.target.value)}
                placeholder="I had two aloo parathas with curd and a cup of tea"
                className={inputClassName}
              />
            </FormField>
            <FormField label="Meal name (optional)" htmlFor="food-meal">
              <input id="food-meal" maxLength={128} value={mealName} onChange={(event) => setMealName(event.target.value)} className={inputClassName} placeholder="Breakfast" />
            </FormField>
            <MutationError message={error} />
            <button type="submit" className={`${buttonClassName} w-full`}>
              Estimate meal
            </button>
          </form>
        </DialogContent>
      </Dialog>
      {editingItem ? (
        <form
          onSubmit={saveItem}
          className="mb-5 grid gap-3 rounded-xl border-2 border-primary bg-card p-4 sm:grid-cols-2"
          aria-label="Edit food serving"
        >
          <div className="sm:col-span-2">
            <h2 className="font-semibold">
              Edit {editingItem.item.normalized_name}
            </h2>
            <p className="text-xs text-muted-foreground">
              Serving edits require updated calories and protein.
            </p>
          </div>
          {[
            ['food-quantity', 'Quantity', quantity, setQuantity],
            ['food-unit', 'Unit', unit, setUnit],
            ['food-calories', 'Calories', calories, setCalories],
            ['food-protein', 'Protein grams', protein, setProtein],
          ].map(([id, label, value, setter]) => (
            <FormField key={String(id)} label={String(label)} htmlFor={String(id)}>
              <input
                id={String(id)}
                value={String(value)}
                onChange={(event) =>
                  (setter as (next: string) => void)(event.target.value)
                }
                required
                className={inputClassName}
              />
            </FormField>
          ))}
          <div className="flex gap-2 sm:col-span-2">
            <button type="submit" className={buttonClassName}>
              Save serving
            </button>
            <button
              type="button"
              onClick={() => setEditingItem(null)}
              className={secondaryButtonClassName}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : null}
      {manualLog ? (
        <form
          onSubmit={saveManualNutrition}
          className="mb-5 grid gap-3 rounded-xl border-2 border-primary bg-card p-4 sm:grid-cols-2"
          aria-label="Enter nutrition manually"
        >
          <div className="sm:col-span-2">
            <h2 className="font-semibold">Enter nutrition manually</h2>
            <p className="text-xs text-muted-foreground">
              These values come from you. PR-Agent will not estimate or verify
              them.
            </p>
          </div>
          <FormField label="Food name" htmlFor="manual-food-name">
            <input
              id="manual-food-name"
              required
              maxLength={255}
              value={manualName}
              onChange={(event) => setManualName(event.target.value)}
              className={inputClassName}
            />
          </FormField>
          <FormField label="Calories" htmlFor="manual-food-calories">
            <input
              id="manual-food-calories"
              required
              type="number"
              min="0"
              step="0.01"
              value={manualCalories}
              onChange={(event) => setManualCalories(event.target.value)}
              className={inputClassName}
            />
          </FormField>
          <FormField label="Protein grams" htmlFor="manual-food-protein">
            <input
              id="manual-food-protein"
              required
              type="number"
              min="0"
              step="0.001"
              value={manualProtein}
              onChange={(event) => setManualProtein(event.target.value)}
              className={inputClassName}
            />
          </FormField>
          <div className="flex gap-2 sm:col-span-2">
            <button type="submit" className={buttonClassName}>
              Save manual values
            </button>
            <button
              type="button"
              onClick={() => setManualLog(null)}
              className={secondaryButtonClassName}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : null}
      <ResourceList
        resource={{ ...resource, data: resource.data?.logs || null }}
        emptyLabel={viewMode === 'day' ? 'No food logs for this day.' : 'No food logs yet.'}
      >
        {(resource.data?.logs || []).map((log) => (
          <Card key={log.id}>
            <div className="flex items-start justify-between gap-3">
              <div className="min-w-0">
                <h2 className="break-words font-semibold">
                  {log.meal_name || 'Meal'}
                </h2>
                <p className="break-words text-sm text-muted-foreground">
                  {log.original_text}
                </p>
                <p className="mt-1 text-xs font-medium text-muted-foreground">
                  {log.user_local_date}
                </p>
              </div>
              <span className="rounded-full bg-muted px-2 py-1 text-xs">
                {log.status}
              </span>
            </div>
            {log.clarification_question ? (
              <div className="mt-3 rounded-lg bg-amber-500/10 p-3 text-sm">
                <p>{log.clarification_question}</p>
                {!log.items.length ? (
                  <button
                    type="button"
                    className={`${secondaryButtonClassName} mt-3`}
                    onClick={() => {
                      setManualLog(log);
                      setManualName(log.meal_name || log.original_text.slice(0, 255));
                      setManualCalories('');
                      setManualProtein('');
                    }}
                  >
                    Enter calories and protein
                  </button>
                ) : null}
              </div>
            ) : null}
            <ul className="mt-3 space-y-2">
              {log.items.map((item) => (
                <li key={item.id} className="rounded-lg bg-muted/60 p-3 text-sm">
                  <div className="flex items-start justify-between gap-2">
                    <div>
                      <p className="font-medium">{item.normalized_name}</p>
                      <p className="text-muted-foreground">
                        {item.quantity_value} {item.quantity_unit} · ≈{' '}
                        {item.calories} kcal · {item.protein_grams} g protein
                      </p>
                    </div>
                    <button
                      type="button"
                      className={secondaryButtonClassName}
                      onClick={() => {
                        setEditingItem({ log, item });
                        setQuantity(item.quantity_value || '');
                        setUnit(item.quantity_unit || '');
                        setCalories(item.calories);
                        setProtein(item.protein_grams);
                      }}
                      aria-label={`Edit ${item.normalized_name} serving`}
                    >
                      <Edit3 className="h-4 w-4" aria-hidden />
                    </button>
                  </div>
                </li>
              ))}
            </ul>
            {log.visible_assumptions.length ? (
              <details className="mt-3 text-sm">
                <summary className="cursor-pointer font-medium">
                  Visible assumptions
                </summary>
                <ul className="mt-2 list-disc space-y-1 pl-5 text-muted-foreground">
                  {log.visible_assumptions.map((assumption) => (
                    <li key={assumption}>{assumption}</li>
                  ))}
                </ul>
              </details>
            ) : null}
            <p className="mt-3 text-sm font-medium">
              Approximately {log.total_calories} kcal ·{' '}
              {log.total_protein_grams} g protein
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              {log.status === 'draft' && !log.clarification_question ? (
                <button
                  type="button"
                  className={buttonClassName}
                  onClick={() => void confirm(log)}
                >
                  Confirm meal
                </button>
              ) : null}
              <button
                type="button"
                className={destructiveButtonClassName}
                onClick={() => void remove(log)}
              >
                <Trash2 className="mr-2 h-4 w-4" aria-hidden />
                Delete meal
              </button>
            </div>
          </Card>
        ))}
      </ResourceList>
    </>
  );
}
