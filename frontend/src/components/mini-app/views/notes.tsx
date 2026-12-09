'use client';

import { Pin, Plus } from 'lucide-react';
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
import type { Note } from '@/lib/public-types';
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

export function NotesScreen() {
  const [rangeMode, setRangeMode] = useState<HistoryRangeMode>('all');
  const [selectedDate, setSelectedDate] = useState(localDate());
  const [selectedMonth, setSelectedMonth] = useState(localDate().slice(0, 7));
  const range = historyDateRange(rangeMode, selectedDate, selectedMonth);
  const rangeQuery = range
    ? `start_date=${range.startDate}&end_date=${range.endDate}&timezone=${encodeURIComponent(localTimezone)}&`
    : '';
  const resource = useApiResource(
    () => fetchAPI<Note[]>(`/api/v2/notes?${rangeQuery}limit=100`),
    `${rangeMode}:${selectedDate}:${selectedMonth}`,
  );
  const [title, setTitle] = useState('');
  const [body, setBody] = useState('');
  const [tags, setTags] = useState('');
  const [editing, setEditing] = useState<Note | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      if (editing) {
        await fetchAPI(`/api/v2/notes/${editing.id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            version: editing.version,
            title: title.trim() || body.split('\n')[0].slice(0, 80),
            body,
            tags: parseTags(tags),
          }),
        });
      } else {
        await fetchAPI('/api/v2/notes', {
          method: 'POST',
          body: JSON.stringify({
            title: title.trim() || null,
            body,
            tags: parseTags(tags),
            capture_source: 'mini_app',
            idempotency_key: idempotencyKey('note'),
          }),
        });
      }
      setTitle('');
      setBody('');
      setTags('');
      setEditing(null);
      setDialogOpen(false);
      await resource.reload();
    } catch (mutationError) {
      setError(
        mutationError instanceof Error
          ? mutationError.message
          : 'Unable to save note.',
      );
    }
  }

  async function patch(record: Note, values: Record<string, unknown>) {
    await fetchAPI(`/api/v2/notes/${record.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ version: record.version, ...values }),
    });
    await resource.reload();
  }

  async function remove(record: Note) {
    if (!window.confirm('Delete this note permanently?')) return;
    await fetchAPI(`/api/v2/notes/${record.id}`, { method: 'DELETE' });
    await resource.reload();
  }

  return (
    <>
      <ScreenHeading title="Notes" description="Searchable private notes, with important items pinned first." action={<button type="button" className={buttonClassName} onClick={() => { setEditing(null); setTitle(''); setBody(''); setTags(''); setDialogOpen(true); }}><Plus className="mr-2 h-4 w-4" aria-hidden />Add</button>} />
      <HistoryRangePicker
        label="Notes"
        mode={rangeMode}
        onModeChange={setRangeMode}
        selectedDate={selectedDate}
        onDateChange={setSelectedDate}
        selectedMonth={selectedMonth}
        onMonthChange={setSelectedMonth}
      />
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="sm:max-w-lg">
          <DialogHeader><DialogTitle>{editing ? 'Edit note' : 'Add note'}</DialogTitle><DialogDescription>Keep a private thought, reference, or follow-up.</DialogDescription></DialogHeader>
      <form onSubmit={submit} className="space-y-3">
        <FormField label="Title (optional)" htmlFor="note-title">
          <input
            id="note-title"
            maxLength={255}
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            className={inputClassName}
          />
        </FormField>
        <FormField label="Note" htmlFor="note-body">
          <textarea
            id="note-body"
            required
            maxLength={10_000}
            rows={3}
            value={body}
            onChange={(event) => setBody(event.target.value)}
            className={inputClassName}
          />
        </FormField>
        <FormField label="Tags (optional, comma separated)" htmlFor="note-tags">
          <input
            id="note-tags"
            value={tags}
            onChange={(event) => setTags(event.target.value)}
            maxLength={500}
            className={inputClassName}
          />
        </FormField>
        <MutationError message={error} />
        <button type="submit" className={buttonClassName}>
          {editing ? 'Save edit' : 'Add note'}
        </button>
      </form>
        </DialogContent>
      </Dialog>
      <ResourceList
        resource={resource}
        emptyLabel={rangeMode === 'all' ? 'No notes yet.' : 'No notes in this period.'}
      >
        {(resource.data || []).map((record) => (
          <Card key={record.id}>
            <div className="flex items-start gap-2">
              {record.pinned ? (
                <Pin className="mt-0.5 h-4 w-4 text-primary" aria-label="Pinned" />
              ) : null}
              <div className="min-w-0 flex-1">
                <h2 className="break-words font-semibold">{record.title}</h2>
                <p className="mt-1 whitespace-pre-wrap break-words text-sm text-muted-foreground">
                  {record.body}
                </p>
                {record.tags.length ? (
                  <p className="mt-2 text-xs text-muted-foreground">
                    Tags: {record.tags.join(', ')}
                  </p>
                ) : null}
                <p className="mt-2 text-xs text-muted-foreground">
                  Saved {formatDateTime(record.created_at)}
                </p>
              </div>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                className={secondaryButtonClassName}
                onClick={() => void patch(record, { pinned: !record.pinned })}
                aria-label={record.pinned ? 'Unpin note' : 'Pin note'}
              >
                <Pin className="mr-2 h-4 w-4" aria-hidden />
                {record.pinned ? 'Unpin' : 'Pin'}
              </button>
              <RecordActions
                onEdit={() => {
                  setEditing(record);
                  setTitle(record.title);
                  setBody(record.body);
                  setTags(record.tags.join(', '));
                  setDialogOpen(true);
                }}
                onDelete={() => void remove(record)}
              />
            </div>
          </Card>
        ))}
      </ResourceList>
    </>
  );
}
