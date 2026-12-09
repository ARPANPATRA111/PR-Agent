'use client';

import {
  Check,
  Edit3,
  Flag,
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
import type { Goal } from '@/lib/public-types';
import {
  buttonClassName,
  destructiveButtonClassName,
  FormField,
  inputClassName,
  ScreenHeading,
  secondaryButtonClassName,
} from '../screen-kit';
import {
  idempotencyKey,
  formatDecimal,
  Card,
  MutationError,
  ResourceList,
} from './shared';

export function GoalsScreen() {
  const resource = useApiResource(
    () => fetchAPI<Goal[]>('/api/v2/goals?limit=100'),
    '',
  );
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [target, setTarget] = useState('');
  const [unit, setUnit] = useState('');
  const [currentValue, setCurrentValue] = useState('0');
  const [editing, setEditing] = useState<Goal | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      if (editing) {
        await fetchAPI(`/api/v2/goals/${editing.id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            version: editing.version,
            title,
            description: description || null,
            target_value: target || null,
            current_value: currentValue,
            unit: unit || null,
          }),
        });
      } else {
        await fetchAPI('/api/v2/goals', {
          method: 'POST',
          body: JSON.stringify({
            title,
            description: description || null,
            target_value: target || null,
            unit: unit || null,
            idempotency_key: idempotencyKey('goal'),
          }),
        });
      }
      setTitle('');
      setDescription('');
      setTarget('');
      setUnit('');
      setCurrentValue('0');
      setEditing(null);
      setDialogOpen(false);
      await resource.reload();
    } catch (mutationError) {
      setError(
        mutationError instanceof Error
          ? mutationError.message
          : 'Unable to save goal.',
      );
    }
  }

  async function patch(record: Goal, values: Record<string, unknown>) {
    await fetchAPI(`/api/v2/goals/${record.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ version: record.version, ...values }),
    });
    await resource.reload();
  }

  async function remove(record: Goal) {
    if (!window.confirm('Delete this goal permanently?')) return;
    await fetchAPI(`/api/v2/goals/${record.id}`, { method: 'DELETE' });
    await resource.reload();
  }

  return (
    <>
      <ScreenHeading
        title="Goals"
        description="Active targets, progress, and completion status."
        action={<button type="button" className={buttonClassName} onClick={() => { setEditing(null); setTitle(''); setDescription(''); setTarget(''); setUnit(''); setCurrentValue('0'); setDialogOpen(true); }}><Plus className="mr-2 h-4 w-4" aria-hidden />Add</button>}
      />
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
          <DialogHeader><DialogTitle>{editing ? 'Edit goal' : 'Add goal'}</DialogTitle><DialogDescription>Define a target and update its measurable progress.</DialogDescription></DialogHeader>
      <form onSubmit={submit} className="grid gap-3 sm:grid-cols-2">
        {editing ? (
          <p className="text-sm font-medium sm:col-span-2">Editing goal</p>
        ) : null}
        <div className="sm:col-span-2">
          <FormField label="Goal" htmlFor="goal-title">
            <input
              id="goal-title"
              required
              maxLength={255}
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              className={inputClassName}
            />
          </FormField>
        </div>
        <div className="sm:col-span-2">
          <FormField label="Description (optional)" htmlFor="goal-description">
            <textarea
              id="goal-description"
              maxLength={10_000}
              rows={3}
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              className={inputClassName}
            />
          </FormField>
        </div>
        <FormField label="Target (optional)" htmlFor="goal-target">
          <input
            id="goal-target"
            type="number"
            min="0"
            step="0.0001"
            value={target}
            onChange={(event) => setTarget(event.target.value)}
            className={inputClassName}
          />
        </FormField>
        <FormField label="Unit (optional)" htmlFor="goal-unit">
          <input
            id="goal-unit"
            maxLength={32}
            value={unit}
            onChange={(event) => setUnit(event.target.value)}
            className={inputClassName}
          />
        </FormField>
        {editing ? (
          <FormField label="Current progress" htmlFor="goal-current">
            <input
              id="goal-current"
              type="number"
              min="0"
              step="0.0001"
              required
              value={currentValue}
              onChange={(event) => setCurrentValue(event.target.value)}
              className={inputClassName}
            />
          </FormField>
        ) : null}
        <div className="sm:col-span-2">
          <MutationError message={error} />
          <button type="submit" className={`${buttonClassName} mt-2`}>
            <Flag className="mr-2 h-4 w-4" aria-hidden />
            {editing ? 'Save goal' : 'Add goal'}
          </button>
          {editing ? (
            <button
              type="button"
              className={`${secondaryButtonClassName} ml-2`}
              onClick={() => {
                setEditing(null);
                setTitle('');
                setDescription('');
                setTarget('');
                setUnit('');
                setCurrentValue('0');
              }}
            >
              Cancel
            </button>
          ) : null}
        </div>
      </form>
        </DialogContent>
      </Dialog>
      <ResourceList resource={resource} emptyLabel="No goals yet.">
        {(resource.data || []).map((record) => (
          <Card key={record.id}>
            <h2 className="break-words font-semibold">{record.title}</h2>
            {record.description ? (
              <p className="mt-1 whitespace-pre-wrap break-words text-sm text-muted-foreground">
                {record.description}
              </p>
            ) : null}
            <p className="mt-1 text-sm text-muted-foreground">
              {formatDecimal(record.current_value)}
              {record.target_value !== null ? ` / ${formatDecimal(record.target_value)}` : ''}
              {record.unit ? ` ${record.unit}` : ''} · {record.status}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className={secondaryButtonClassName}
                onClick={() => {
                  setEditing(record);
                  setTitle(record.title);
                  setDescription(record.description || '');
                  setTarget(record.target_value || '');
                  setCurrentValue(record.current_value);
                  setUnit(record.unit || '');
                  setDialogOpen(true);
                }}
              >
                <Edit3 className="mr-2 h-4 w-4" aria-hidden />
                Edit
              </button>
              <button
                type="button"
                className={secondaryButtonClassName}
                onClick={() =>
                  void patch(record, {
                    status:
                      record.status === 'paused' ? 'active' : 'paused',
                  })
                }
              >
                {record.status === 'paused' ? 'Resume' : 'Pause'}
              </button>
              <button
                type="button"
                className={secondaryButtonClassName}
                onClick={() =>
                  void patch(record, { status: 'completed' })
                }
              >
                <Check className="mr-2 h-4 w-4" aria-hidden />
                Complete
              </button>
              <button
                type="button"
                className={destructiveButtonClassName}
                onClick={() => void remove(record)}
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
