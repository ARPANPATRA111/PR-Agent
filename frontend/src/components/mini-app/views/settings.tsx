'use client';

import { Download, Trash2 } from 'lucide-react';
import { useState } from 'react';
import { fetchAPI, formatDateTime } from '@/lib/utils';
import { useApiResource } from '@/lib/use-api-resource';
import type { NutritionPreferences, SchedulePreferences, ScreenName } from '@/lib/public-types';
import {
  buttonClassName,
  destructiveButtonClassName,
  ErrorState,
  FormField,
  inputClassName,
  LoadingState,
  ScreenHeading,
  secondaryButtonClassName,
} from '../screen-kit';
import { MutationError } from './shared';

export function SettingsScreen({
  onNavigate,
}: {
  onNavigate?: (screen: ScreenName) => void;
} = {}) {
  const resource = useApiResource(async () => {
    const [settings, nutrition] = await Promise.all([
      fetchAPI<SchedulePreferences>('/api/v2/schedule-preferences'),
      fetchAPI<NutritionPreferences>('/api/v2/nutrition/preferences'),
    ]);
    return { settings, nutrition };
  }, '');
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (resource.loading) return <LoadingState label="Loading settings" />;
  if (resource.error) {
    return <ErrorState message={resource.error} retry={resource.reload} />;
  }
  if (!resource.data) return null;

  return (
    <>
      <ScreenHeading
        title="Settings"
        description="Timezone, nutrition targets, and confirmation preferences."
      />
      <SettingsForm
        key={`${resource.data.nutrition.version}:${resource.data.settings.digest_version}`}
        initial={resource.data}
        onSaved={async (payload) => {
          setSaved(false);
          setError(null);
          try {
            const schedule = await fetchAPI<SchedulePreferences>(
              '/api/v2/schedule-preferences',
              {
                method: 'PATCH',
                body: JSON.stringify({
                  preference_version:
                    resource.data!.settings.preference_version,
                  digest_version: resource.data!.settings.digest_version,
                  timezone: payload.timezone,
                  sunday_digest_enabled: payload.sundayDigestEnabled,
                  sunday_digest_time: payload.sundayDigestTime,
                }),
              },
            );
            await fetchAPI('/api/v2/nutrition/preferences', {
              method: 'PATCH',
              body: JSON.stringify({
                version: schedule.preference_version,
                timezone: payload.timezone,
                calorie_target: payload.calorieTarget || null,
                protein_target_grams: payload.proteinTarget || null,
                default_milk_serving_ml: payload.milkServing,
                measurement_system: payload.measurementSystem,
                nutrition_confirmation_required:
                  payload.confirmationRequired,
              }),
            });
            setSaved(true);
            await resource.reload();
          } catch (mutationError) {
            setError(
              mutationError instanceof Error
                ? mutationError.message
                : 'Unable to save settings.',
            );
          }
        }}
      />
      {saved ? (
        <p className="mt-3 text-sm text-primary" role="status">
          Settings saved.
        </p>
      ) : null}
      <MutationError message={error} />
      <div className="mt-5 rounded-xl border bg-card p-4 shadow-sm">
        <h2 className="font-semibold">Account &amp; data</h2>
        <p className="mt-1 text-sm text-muted-foreground">
          Download a private copy or permanently delete your account.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <button
            type="button"
            className={secondaryButtonClassName}
            onClick={() => onNavigate?.('export')}
          >
            <Download className="mr-2 h-4 w-4" aria-hidden />
            Export data
          </button>
          <button
            type="button"
            className={destructiveButtonClassName}
            onClick={() => onNavigate?.('account')}
          >
            <Trash2 className="mr-2 h-4 w-4" aria-hidden />
            Delete account
          </button>
        </div>
      </div>
    </>
  );
}

function SettingsForm({
  initial,
  onSaved,
}: {
  initial: {
    settings: SchedulePreferences;
    nutrition: NutritionPreferences;
  };
  onSaved: (values: {
    timezone: string;
    calorieTarget: string;
    proteinTarget: string;
    milkServing: string;
    measurementSystem: 'metric' | 'imperial';
    confirmationRequired: boolean;
    sundayDigestEnabled: boolean;
    sundayDigestTime: string;
  }) => Promise<void>;
}) {
  const [timezone, setTimezone] = useState(initial.settings.timezone);
  const [calorieTarget, setCalorieTarget] = useState(
    initial.nutrition.calorie_target || '',
  );
  const [proteinTarget, setProteinTarget] = useState(
    initial.nutrition.protein_target_grams || '',
  );
  const [milkServing, setMilkServing] = useState(
    initial.nutrition.default_milk_serving_ml,
  );
  const [measurementSystem, setMeasurementSystem] = useState<
    'metric' | 'imperial'
  >(initial.nutrition.measurement_system);
  const [confirmationRequired, setConfirmationRequired] = useState(
    initial.nutrition.nutrition_confirmation_required,
  );
  const [sundayDigestEnabled, setSundayDigestEnabled] = useState(
    initial.settings.sunday_digest_enabled,
  );
  const [sundayDigestTime, setSundayDigestTime] = useState(
    initial.settings.sunday_digest_time.slice(0, 5),
  );

  return (
    <form
      className="space-y-4 rounded-xl border bg-card p-4"
      onSubmit={(event) => {
        event.preventDefault();
        void onSaved({
          timezone,
          calorieTarget,
          proteinTarget,
          milkServing,
          measurementSystem,
          confirmationRequired,
          sundayDigestEnabled,
          sundayDigestTime,
        });
      }}
    >
      <FormField label="IANA timezone" htmlFor="settings-timezone">
        <input
          id="settings-timezone"
          required
          value={timezone}
          onChange={(event) => setTimezone(event.target.value)}
          className={inputClassName}
        />
      </FormField>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField
          label="Your calorie target"
          htmlFor="settings-calories"
          hint="Optional. The app never selects a target for you."
        >
          <input
            id="settings-calories"
            type="number"
            min="0"
            step="0.01"
            value={calorieTarget}
            onChange={(event) => setCalorieTarget(event.target.value)}
            className={inputClassName}
          />
        </FormField>
        <FormField
          label="Your protein target (g)"
          htmlFor="settings-protein"
        >
          <input
            id="settings-protein"
            type="number"
            min="0"
            step="0.001"
            value={proteinTarget}
            onChange={(event) => setProteinTarget(event.target.value)}
            className={inputClassName}
          />
        </FormField>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField
          label="Default milk glass (ml)"
          htmlFor="settings-milk"
        >
          <input
            id="settings-milk"
            type="number"
            min="1"
            max="5000"
            value={milkServing}
            onChange={(event) => setMilkServing(event.target.value)}
            className={inputClassName}
          />
        </FormField>
        <FormField label="Measurement system" htmlFor="settings-units">
          <select
            id="settings-units"
            value={measurementSystem}
            onChange={(event) =>
              setMeasurementSystem(
                event.target.value as 'metric' | 'imperial',
              )
            }
            className={inputClassName}
          >
            <option value="metric">Metric</option>
            <option value="imperial">Imperial</option>
          </select>
        </FormField>
      </div>
      <label className="flex min-h-11 items-center gap-3 rounded-lg border p-3 text-sm">
        <input
          type="checkbox"
          checked={confirmationRequired}
          onChange={(event) =>
            setConfirmationRequired(event.target.checked)
          }
          className="h-5 w-5"
        />
        Always require confirmation before nutrition totals count
      </label>
      <div className="rounded-lg border p-3">
        <label className="flex min-h-11 items-center gap-3 text-sm">
          <input
            type="checkbox"
            checked={sundayDigestEnabled}
            onChange={(event) =>
              setSundayDigestEnabled(event.target.checked)
            }
            className="h-5 w-5"
          />
          Send my private Sunday summary
        </label>
        <FormField
          label="Sunday delivery time"
          htmlFor="settings-digest-time"
          hint="Uses the IANA timezone above."
        >
          <input
            id="settings-digest-time"
            type="time"
            required
            disabled={!sundayDigestEnabled}
            value={sundayDigestTime}
            onChange={(event) => setSundayDigestTime(event.target.value)}
            className={inputClassName}
          />
        </FormField>
        {initial.settings.next_digest_at_utc ? (
          <p className="mt-2 text-xs text-muted-foreground">
            Next delivery:{' '}
            {formatDateTime(initial.settings.next_digest_at_utc)}
          </p>
        ) : null}
      </div>
      <button type="submit" className={buttonClassName}>
        Save settings
      </button>
    </form>
  );
}
