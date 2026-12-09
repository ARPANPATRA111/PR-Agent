'use client';

import { Download } from 'lucide-react';
import { useState } from 'react';
import { API_URL } from '@/lib/utils';
import { buttonClassName, ScreenHeading, secondaryButtonClassName } from '../screen-kit';
import {
  Card,
  MutationError,
} from './shared';

export function ExportScreen() {
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function downloadExport(format: 'json' | 'csv') {
    setStatus(null);
    setError(null);
    try {
      const response = await fetch(
        `${API_URL}/api/v2/account/export?format=${format}`,
        { credentials: 'include' },
      );
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(
          typeof payload.detail === 'string'
            ? payload.detail
            : 'Unable to download export.',
        );
      }
      const blob = await response.blob();
      const contentDisposition =
        response.headers.get('Content-Disposition') || '';
      const filename =
        contentDisposition.match(/filename="([^"]+)"/)?.[1] ||
        `pr-agent-export.${format === 'csv' ? 'zip' : 'json'}`;
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = objectUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(objectUrl);
      setStatus('Your private export download is ready.');
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Unable to request export.',
      );
    }
  }

  return (
    <>
      <ScreenHeading
        title="Export data"
        description="Request a private export of records owned by your account."
      />
      <Card>
        <p className="text-sm text-muted-foreground">
          Exports are generated server-side and must not be shared through a
          public URL.
        </p>
        <div className="mt-4 flex flex-wrap gap-2">
          <button
            type="button"
            className={buttonClassName}
            onClick={() => void downloadExport('json')}
          >
            <Download className="mr-2 h-4 w-4" aria-hidden />
            Download JSON
          </button>
          <button
            type="button"
            className={secondaryButtonClassName}
            onClick={() => void downloadExport('csv')}
          >
            <Download className="mr-2 h-4 w-4" aria-hidden />
            Download CSV ZIP
          </button>
        </div>
        {status ? (
          <p className="mt-3 text-sm text-primary" role="status">
            {status}
          </p>
        ) : null}
        <MutationError message={error} />
      </Card>
    </>
  );
}
