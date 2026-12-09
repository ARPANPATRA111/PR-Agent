'use client';

import { type FormEvent, useState } from 'react';
import { fetchAPI } from '@/lib/utils';
import {
  destructiveButtonClassName,
  FormField,
  inputClassName,
  ScreenHeading,
} from '../screen-kit';
import { MutationError } from './shared';

export function AccountDeletionScreen() {
  const [confirmation, setConfirmation] = useState('');
  const [acknowledged, setAcknowledged] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function deleteAccount(event: FormEvent) {
    event.preventDefault();
    if (
      confirmation !== 'DELETE MY ACCOUNT' ||
      !acknowledged ||
      !window.confirm(
        'Final confirmation: permanently delete your account and records?',
      )
    ) {
      return;
    }
    try {
      await fetchAPI('/api/v2/account', {
        method: 'DELETE',
        body: JSON.stringify({
          confirmation,
          acknowledge: acknowledged,
        }),
      });
      window.dispatchEvent(new Event('pr-agent:session-expired'));
    } catch (requestError) {
      setError(
        requestError instanceof Error
          ? requestError.message
          : 'Unable to delete account.',
      );
    }
  }

  return (
    <>
      <ScreenHeading
        title="Delete account"
        description="This action is permanent and removes public-v2 records."
      />
      <form
        onSubmit={deleteAccount}
        className="space-y-4 rounded-xl border border-destructive/50 bg-destructive/5 p-4"
      >
        <p className="text-sm">
          Type <strong>DELETE MY ACCOUNT</strong>, check the acknowledgement,
          and approve the final browser confirmation. Download an export first
          from the Export data screen if you want a private copy.
        </p>
        <FormField label="Confirmation phrase" htmlFor="delete-confirmation">
          <input
            id="delete-confirmation"
            value={confirmation}
            onChange={(event) => setConfirmation(event.target.value)}
            autoComplete="off"
            className={inputClassName}
          />
        </FormField>
        <label className="flex min-h-11 items-start gap-3 text-sm">
          <input
            type="checkbox"
            checked={acknowledged}
            onChange={(event) => setAcknowledged(event.target.checked)}
            className="mt-0.5 h-5 w-5"
          />
          I understand that confirmed deletion cannot be undone.
        </label>
        <MutationError message={error} />
        <button
          type="submit"
          disabled={
            confirmation !== 'DELETE MY ACCOUNT' || !acknowledged
          }
          className={destructiveButtonClassName}
        >
          Delete my account
        </button>
      </form>
    </>
  );
}
