'use client';

import {
  ArrowDownRight,
  ArrowUpRight,
  Bell,
  CircleDollarSign,
  Flame,
  NotebookPen,
  Plus,
  Utensils,
} from 'lucide-react';

import { fetchAPI } from '@/lib/utils';
import { useApiResource } from '@/lib/use-api-resource';
import type { InsightsOverview, ScreenName } from '@/lib/public-types';
import { haptic } from '@/lib/telegram';
import {
  BarList,
  BudgetMeter,
  ColumnChart,
  shortDay,
  wholeMoney,
} from '../charts';
import {
  ErrorState,
  LoadingState,
  ScreenHeading,
  secondaryButtonClassName,
} from '../screen-kit';
import { Card } from './shared';

function Tile({
  label,
  value,
  detail,
  onClick,
}: {
  label: string;
  value: string;
  detail?: React.ReactNode;
  onClick?: () => void;
}) {
  const body = (
    <>
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="mt-1 break-words text-xl font-bold tabular-nums">{value}</p>
      {detail ? (
        <div className="mt-1 text-xs text-muted-foreground">{detail}</div>
      ) : null}
    </>
  );
  return onClick ? (
    <button
      type="button"
      onClick={onClick}
      className="rounded-xl border bg-card p-4 text-left shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
    >
      {body}
    </button>
  ) : (
    <article className="rounded-xl border bg-card p-4 shadow-sm">{body}</article>
  );
}

function SpendDelta({ current, previous }: { current: number; previous: number }) {
  if (!previous) return <span>First month tracked</span>;
  const change = Math.round(((current - previous) / previous) * 100);
  if (change === 0) return <span>Same as last month so far</span>;
  const Icon = change > 0 ? ArrowUpRight : ArrowDownRight;
  return (
    <span className="inline-flex items-center gap-1">
      <Icon className="h-3.5 w-3.5" aria-hidden />
      {Math.abs(change)}% {change > 0 ? 'more' : 'less'} than last month
    </span>
  );
}

function nextReminderLabel(iso: string): string {
  const due = new Date(iso);
  const now = new Date();
  const sameDay = due.toDateString() === now.toDateString();
  const time = due.toLocaleTimeString(undefined, {
    hour: 'numeric',
    minute: '2-digit',
  });
  return sameDay
    ? `Today, ${time}`
    : `${due.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' })}, ${time}`;
}

export function HomeScreen({
  onNavigate,
}: {
  onNavigate: (screen: ScreenName) => void;
}) {
  const resource = useApiResource(
    () => fetchAPI<InsightsOverview>('/api/v2/insights/overview'),
    'overview',
  );
  const go = (screen: ScreenName) => {
    haptic('selection');
    onNavigate(screen);
  };
  const data = resource.data;
  const currency = data?.spending.currency ?? 'INR';
  const money = (value: number) => wholeMoney(value, currency);
  const nutrition = data?.nutrition;
  const nextReminder = data?.upcoming_reminders[0];

  return (
    <>
      <ScreenHeading
        title="Today"
        description={
          data
            ? new Date(`${data.today}T12:00:00`).toLocaleDateString(undefined, {
                weekday: 'long',
                day: 'numeric',
                month: 'long',
              })
            : 'Your private overview.'
        }
      />
      {resource.loading ? <LoadingState label="Loading today" /> : null}
      {resource.error ? (
        <ErrorState message={resource.error} retry={resource.reload} />
      ) : null}
      {data ? (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3">
            <Tile
              label="Spent this month"
              value={money(data.spending.month_expense_minor)}
              detail={
                <SpendDelta
                  current={data.spending.month_expense_minor}
                  previous={data.spending.previous_month_same_period_minor}
                />
              }
              onClick={() => go('money')}
            />
            <Tile
              label="Streak"
              value={`${data.activity.streak_days} ${
                data.activity.streak_days === 1 ? 'day' : 'days'
              }`}
              detail={
                <span className="inline-flex items-center gap-1">
                  <Flame className="h-3.5 w-3.5" aria-hidden />
                  {data.activity.active_days_last_30} active days in 30
                </span>
              }
            />
            <Tile
              label="Calories today"
              value={
                nutrition?.today_calories
                  ? `≈ ${Math.round(nutrition.today_calories).toLocaleString()}`
                  : '—'
              }
              detail={
                nutrition?.calorie_target
                  ? `Target ${Math.round(nutrition.calorie_target).toLocaleString()} kcal`
                  : 'Log a meal to start'
              }
              onClick={() => go('nutrition')}
            />
            <Tile
              label="Next reminder"
              value={nextReminder ? nextReminder.title : 'None'}
              detail={
                nextReminder ? (
                  <span className="inline-flex items-center gap-1">
                    <Bell className="h-3.5 w-3.5" aria-hidden />
                    {nextReminderLabel(nextReminder.next_run_at_utc)}
                  </span>
                ) : (
                  'Say "remind me…" in the chat'
                )
              }
              onClick={() => go('reminders')}
            />
          </div>

          <Card>
            <h2 className="mb-3 font-semibold">Spending, last 14 days</h2>
            <ColumnChart
              title="Daily spending over the last 14 days"
              data={data.spending.daily.map((day) => ({
                key: day.date,
                label: shortDay(day.date),
                value: day.amount_minor,
              }))}
              format={money}
              emptyText='No spending in the last two weeks. Try "chai 40 rs" in the chat.'
            />
          </Card>

          {data.spending.month_by_category.length ? (
            <Card>
              <h2 className="mb-3 font-semibold">This month by category</h2>
              <BarList
                rows={data.spending.month_by_category.map((row) => ({
                  label: row.category,
                  value: row.amount_minor,
                }))}
                format={money}
              />
            </Card>
          ) : null}

          <Card>
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="font-semibold">Budgets</h2>
              <button
                type="button"
                onClick={() => go('money')}
                className="text-sm font-medium text-primary"
              >
                {data.budgets.length ? 'Manage' : 'Set one'}
              </button>
            </div>
            {data.budgets.length ? (
              <div className="space-y-4">
                {data.budgets.map((budget) => (
                  <BudgetMeter
                    key={budget.id}
                    category={budget.category}
                    percent={budget.percent}
                    spent={wholeMoney(budget.spent_minor, budget.currency)}
                    limit={wholeMoney(budget.limit_minor, budget.currency)}
                  />
                ))}
              </div>
            ) : (
              <p className="text-sm text-muted-foreground">
                Set a monthly limit per category and I will warn you at 80% and
                100%.
              </p>
            )}
          </Card>

          {nutrition && nutrition.daily_calories.some((day) => day.calories) ? (
            <Card>
              <h2 className="mb-3 font-semibold">Calories, last 7 days</h2>
              <ColumnChart
                title="Calories per day over the last 7 days"
                data={nutrition.daily_calories.map((day) => ({
                  key: day.date,
                  label: shortDay(day.date),
                  value: Math.round(day.calories ?? 0),
                }))}
                format={(value) => `${value.toLocaleString()} kcal`}
                reference={
                  nutrition.calorie_target
                    ? {
                        value: nutrition.calorie_target,
                        label: `Target ${Math.round(nutrition.calorie_target).toLocaleString()}`,
                      }
                    : null
                }
                emptyText="No meals logged this week."
              />
            </Card>
          ) : null}

          {data.goals.length ? (
            <Card>
              <div className="mb-3 flex items-center justify-between gap-2">
                <h2 className="font-semibold">Goals</h2>
                <button
                  type="button"
                  onClick={() => go('goals')}
                  className="text-sm font-medium text-primary"
                >
                  View all
                </button>
              </div>
              <ul className="space-y-3">
                {data.goals.map((goal) => (
                  <li key={goal.id} className="space-y-1">
                    <div className="flex items-baseline justify-between gap-3 text-sm">
                      <span className="truncate">{goal.title}</span>
                      <span className="shrink-0 tabular-nums text-muted-foreground">
                        {goal.percent !== null ? `${goal.percent}%` : 'Open'}
                      </span>
                    </div>
                    {goal.percent !== null ? (
                      <div className="h-2 w-full rounded bg-muted">
                        <div
                          className="h-full rounded-r bg-primary"
                          style={{ width: `${Math.max(2, goal.percent)}%` }}
                        />
                      </div>
                    ) : null}
                  </li>
                ))}
              </ul>
            </Card>
          ) : null}

          <div>
            <h2 className="mb-2 text-sm font-semibold">Quick add</h2>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              {(
                [
                  ['work', 'Work log', Plus],
                  ['notes', 'Note', NotebookPen],
                  ['money', 'Expense', CircleDollarSign],
                  ['nutrition', 'Food', Utensils],
                ] as const
              ).map(([screen, label, Icon]) => (
                <button
                  key={screen}
                  type="button"
                  onClick={() => go(screen)}
                  className={secondaryButtonClassName}
                >
                  <Icon className="mr-2 h-4 w-4" aria-hidden />
                  {label}
                </button>
              ))}
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
