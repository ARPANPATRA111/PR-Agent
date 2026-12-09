'use client';

import {
  Bell,
  Edit3,
  Pause,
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
import { fetchAPI, formatDateTime } from '@/lib/utils';
import { useApiResource } from '@/lib/use-api-resource';
import type { Reminder } from '@/lib/public-types';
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
  localDateTimeValue,
  idempotencyKey,
  Card,
  MutationError,
  ResourceList,
} from './shared';

export function RemindersScreen() {
  const resource = useApiResource(
    () => fetchAPI<Reminder[]>('/api/v2/reminders?limit=100'),
    '',
  );
  const [title, setTitle] = useState('');
  const [scheduleType, setScheduleType] =
    useState<Reminder['schedule_type']>('once');
  const [startAt, setStartAt] = useState('');
  const [editing, setEditing] = useState<Reminder | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      const local = new Date(startAt);
      const weekday =
        scheduleType === 'weekly'
          ? local.getDay() === 0
            ? 6
            : local.getDay() - 1
          : null;
      if (editing) {
        await fetchAPI(`/api/v2/reminders/${editing.id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            version: editing.version,
            title,
            start_at_local: startAt,
            timezone: localTimezone,
            weekday,
          }),
        });
      } else {
        await fetchAPI('/api/v2/reminders', {
          method: 'POST',
          body: JSON.stringify({
            title,
            schedule_type: scheduleType,
            start_at_local: startAt,
            timezone: localTimezone,
            weekday,
            idempotency_key: idempotencyKey('reminder'),
          }),
        });
      }
      setTitle('');
      setStartAt('');
      setEditing(null);
      setDialogOpen(false);
      await resource.reload();
    } catch (mutationError) {
      setError(
        mutationError instanceof Error
          ? mutationError.message
          : 'Unable to create reminder.',
      );
    }
  }

  async function toggle(record: Reminder) {
    await fetchAPI(`/api/v2/reminders/${record.id}`, {
      method: 'PATCH',
      body: JSON.stringify({
        version: record.version,
        enabled: !record.enabled,
      }),
    });
    await resource.reload();
  }

  async function remove(record: Reminder) {
    if (!window.confirm('Delete this reminder permanently?')) return;
    await fetchAPI(`/api/v2/reminders/${record.id}`, { method: 'DELETE' });
    await resource.reload();
  }

  return (
    <>
      <ScreenHeading
        title="Reminders"
        description="Upcoming and recurring schedules in your timezone."
        action={<button type="button" className={buttonClassName} onClick={() => { setEditing(null); setTitle(''); setStartAt(''); setScheduleType('once'); setDialogOpen(true); }}><Plus className="mr-2 h-4 w-4" aria-hidden />Add</button>}
      />
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader><DialogTitle>{editing ? 'Edit reminder' : 'Add reminder'}</DialogTitle><DialogDescription>Schedule a one-time or recurring notification.</DialogDescription></DialogHeader>
      <form onSubmit={submit} className="space-y-3">
        {editing ? (
          <p className="text-sm font-medium">Editing reminder</p>
        ) : null}
        <FormField label="Reminder" htmlFor="reminder-title">
          <input
            id="reminder-title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            required
            maxLength={255}
            className={inputClassName}
          />
        </FormField>
        <FormField label="Frequency" htmlFor="reminder-frequency">
          <select
            id="reminder-frequency"
            value={scheduleType}
            onChange={(event) =>
              setScheduleType(
                event.target.value as Reminder['schedule_type'],
              )
            }
            className={inputClassName}
            disabled={Boolean(editing)}
          >
            <option value="once">One time</option>
            <option value="daily">Daily</option>
            <option value="weekly">Weekly</option>
          </select>
        </FormField>
        <FormField label="First occurrence" htmlFor="reminder-start">
          <input
            id="reminder-start"
            type="datetime-local"
            value={startAt}
            onChange={(event) => setStartAt(event.target.value)}
            required
            className={inputClassName}
          />
        </FormField>
        <MutationError message={error} />
        <button type="submit" className={buttonClassName}>
          <Bell className="mr-2 h-4 w-4" aria-hidden />
          {editing ? 'Save reminder' : 'Add reminder'}
        </button>
        {editing ? (
          <button
            type="button"
            className={`${secondaryButtonClassName} ml-2`}
            onClick={() => {
              setEditing(null);
              setTitle('');
              setStartAt('');
              setScheduleType('once');
            }}
          >
            Cancel
          </button>
        ) : null}
      </form>
        </DialogContent>
      </Dialog>
      <ResourceList resource={resource} emptyLabel="No reminders yet.">
        {(resource.data || []).map((record) => (
          <Card key={record.id}>
            <h2 className="break-words font-semibold">{record.title}</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              {record.schedule_type} ·{' '}
              {record.next_run_at_utc
                ? formatDateTime(record.next_run_at_utc)
                : 'No next run'}{' '}
              · {record.enabled ? 'Active' : 'Paused'}
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className={secondaryButtonClassName}
                onClick={() => {
                  setEditing(record);
                  setTitle(record.title);
                  setScheduleType(record.schedule_type);
                  setStartAt(localDateTimeValue(record.next_run_at_utc));
                  setDialogOpen(true);
                }}
              >
                <Edit3 className="mr-2 h-4 w-4" aria-hidden />
                Edit
              </button>
              <button
                type="button"
                className={secondaryButtonClassName}
                onClick={() => void toggle(record)}
              >
                <Pause className="mr-2 h-4 w-4" aria-hidden />
                {record.enabled ? 'Pause' : 'Resume'}
              </button>
              <button
                type="button"
                className={destructiveButtonClassName}
                onClick={() => void remove(record)}
                aria-label={`Delete reminder ${record.title}`}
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
