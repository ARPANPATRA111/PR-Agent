'use client';

import { Plus, Save } from 'lucide-react';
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
import type { WorkLog } from '@/lib/public-types';
import {
  buttonClassName,
  FormField,
  inputClassName,
  ScreenHeading,
  secondaryButtonClassName,
} from '../screen-kit';
import {
  localTimezone,
  localDate,
  idempotencyKey,
  parseTags,
  HistoryRangeMode,
  historyDateRange,
  HistoryRangePicker,
  Card,
  MutationError,
  ResourceList,
  RecordActions,
} from './shared';

export function WorkLogsScreen() {
  const [rangeMode, setRangeMode] = useState<HistoryRangeMode>('all');
  const [selectedDate, setSelectedDate] = useState(localDate());
  const [selectedMonth, setSelectedMonth] = useState(localDate().slice(0, 7));
  const range = historyDateRange(rangeMode, selectedDate, selectedMonth);
  const rangeQuery = range
    ? `start_date=${range.startDate}&end_date=${range.endDate}&`
    : '';
  const resource = useApiResource(
    () => fetchAPI<WorkLog[]>(`/api/v2/work-logs?${rangeQuery}limit=100`),
    `${rangeMode}:${selectedDate}:${selectedMonth}`,
  );
  const [text, setText] = useState('');
  const [category, setCategory] = useState('');
  const [tags, setTags] = useState('');
  const [editing, setEditing] = useState<WorkLog | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setError(null);
    try {
      if (editing) {
        await fetchAPI(`/api/v2/work-logs/${editing.id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            version: editing.version,
            original_text: text,
            category: category || null,
            tags: parseTags(tags),
          }),
        });
      } else {
        await fetchAPI('/api/v2/work-logs', {
          method: 'POST',
          body: JSON.stringify({
            original_text: text,
            category: category || null,
            tags: parseTags(tags),
            timezone: localTimezone,
            capture_source: 'mini_app',
            idempotency_key: idempotencyKey('work'),
          }),
        });
      }
      setText('');
      setCategory('');
      setTags('');
      setEditing(null);
      setDialogOpen(false);
      await resource.reload();
    } catch (mutationError) {
      setError(
        mutationError instanceof Error
          ? mutationError.message
          : 'Unable to save work log.',
      );
    } finally {
      setSaving(false);
    }
  }

  async function remove(record: WorkLog) {
    if (!window.confirm('Delete this work log permanently?')) return;
    await fetchAPI(`/api/v2/work-logs/${record.id}`, { method: 'DELETE' });
    await resource.reload();
  }

  return (
    <>
      <ScreenHeading
        title="Work logs"
        description="Review your progress history and activity patterns."
        action={<button type="button" className={buttonClassName} onClick={() => { setEditing(null); setText(''); setCategory(''); setTags(''); setDialogOpen(true); }}><Plus className="mr-2 h-4 w-4" aria-hidden />Add</button>}
      />
      <HistoryRangePicker
        label="Work"
        mode={rangeMode}
        onModeChange={setRangeMode}
        selectedDate={selectedDate}
        onDateChange={setSelectedDate}
        selectedMonth={selectedMonth}
        onMonthChange={setSelectedMonth}
      />
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader><DialogTitle>{editing ? 'Edit work log' : 'Add work log'}</DialogTitle><DialogDescription>Capture a completed task, learning, or blocker.</DialogDescription></DialogHeader>
      <form onSubmit={submit} className="space-y-3">
        <FormField label="What did you complete?" htmlFor="work-text">
          <textarea
            id="work-text"
            value={text}
            onChange={(event) => setText(event.target.value)}
            required
            maxLength={10_000}
            rows={3}
            className={inputClassName}
          />
        </FormField>
        <FormField label="Category (optional)" htmlFor="work-category">
          <input
            id="work-category"
            value={category}
            onChange={(event) => setCategory(event.target.value)}
            maxLength={64}
            className={inputClassName}
          />
        </FormField>
        <FormField label="Tags (optional, comma separated)" htmlFor="work-tags">
          <input
            id="work-tags"
            value={tags}
            onChange={(event) => setTags(event.target.value)}
            maxLength={500}
            className={inputClassName}
          />
        </FormField>
        <MutationError message={error} />
        <div className="flex flex-wrap gap-2">
          <button type="submit" disabled={saving} className={buttonClassName}>
            <Save className="mr-2 h-4 w-4" aria-hidden />
            {editing ? 'Save edit' : 'Add work log'}
          </button>
          {editing ? (
            <button
              type="button"
              className={secondaryButtonClassName}
              onClick={() => {
                setEditing(null);
                setText('');
                setCategory('');
                setTags('');
              }}
            >
              Cancel
            </button>
          ) : null}
        </div>
      </form>
        </DialogContent>
      </Dialog>
      <ResourceList
        resource={resource}
        emptyLabel={rangeMode === 'all' ? 'No work logs yet.' : 'No work logs in this period.'}
      >
        {(resource.data || []).map((record) => (
          <Card key={record.id}>
            <p className="whitespace-pre-wrap break-words text-sm">
              {record.original_text}
            </p>
            <p className="mt-2 text-xs text-muted-foreground">
              {record.category || 'Uncategorized'} ·{' '}
              {formatDateTime(record.logged_at_utc)}
            </p>
            {record.tags.length ? (
              <p className="mt-1 text-xs text-muted-foreground">
                Tags: {record.tags.join(', ')}
              </p>
            ) : null}
            <RecordActions
              onEdit={() => {
                setEditing(record);
                setText(record.original_text);
                setCategory(record.category || '');
                setTags(record.tags.join(', '));
                setDialogOpen(true);
              }}
              onDelete={() => void remove(record)}
            />
          </Card>
        ))}
      </ResourceList>
    </>
  );
}
