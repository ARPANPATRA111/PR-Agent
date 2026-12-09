import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { budgetStatus, niceCeiling, wholeMoney } from './charts';
import { HomeScreen } from './screens';
import { MiniAppShell, tabFor } from './shell';
import type { InsightsOverview } from '@/lib/public-types';

vi.mock('@/lib/auth', () => ({
  useAuth: () => ({ user: { first_name: 'Asha' } }),
}));

function days(count: number, value: (index: number) => number) {
  return Array.from({ length: count }, (_, index) => ({
    date: `2026-12-${String(index + 1).padStart(2, '0')}`,
    amount_minor: value(index),
  }));
}

const overview: InsightsOverview = {
  today: '2026-12-14',
  timezone: 'Asia/Kolkata',
  currency: 'INR',
  spending: {
    currency: 'INR',
    daily: days(14, (index) => (index === 13 ? 45000 : index * 1000)),
    month_expense_minor: 120000,
    month_income_minor: 0,
    previous_month_same_period_minor: 100000,
    month_by_category: [
      { category: 'food', amount_minor: 80000 },
      { category: 'travel', amount_minor: 40000 },
    ],
  },
  activity: {
    streak_days: 4,
    active_days_last_30: 12,
    work_logs_daily: [],
    notes_total: 3,
  },
  nutrition: {
    today_calories: 1240,
    today_protein_grams: 52,
    calorie_target: 2000,
    protein_target_grams: 90,
    daily_calories: [{ date: '2026-12-14', calories: 1240 }],
  },
  budgets: [
    {
      id: 1,
      category: 'food',
      currency: 'INR',
      limit_minor: 100000,
      spent_minor: 80000,
      percent: 80,
    },
  ],
  upcoming_reminders: [
    {
      id: 9,
      title: 'Call Ravi',
      next_run_at_utc: '2030-01-01T12:30:00Z',
      schedule_type: 'once',
    },
  ],
  goals: [
    {
      id: 2,
      title: 'Run 50 km',
      current_value: 10,
      target_value: 50,
      unit: 'km',
      due_date: null,
      percent: 20,
    },
  ],
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('dashboard', () => {
  it('draws the home overview from one request', async () => {
    const requested: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        requested.push(String(url));
        return new Response(JSON.stringify(overview), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );
    const onNavigate = vi.fn();
    const user = userEvent.setup();
    render(<HomeScreen onNavigate={onNavigate} />);

    expect(await screen.findByText('4 days')).toBeInTheDocument();
    expect(requested).toHaveLength(1);
    expect(requested[0]).toContain('/api/v2/insights/overview');
    expect(screen.getByText(/20% more than last month/)).toBeInTheDocument();
    expect(screen.getByText('Call Ravi')).toBeInTheDocument();
    expect(screen.getByText('Near limit')).toBeInTheDocument();
    expect(
      screen.getByRole('img', { name: 'Daily spending over the last 14 days' }),
    ).toBeInTheDocument();

    // Tapping a column reveals its value; every column is reachable.
    // Date wording follows the runner's locale, so match on the value part.
    const columns = screen.getAllByRole('button', { name: /: ₹/ });
    expect(columns).toHaveLength(14);
    await user.click(columns[1]);
    expect(columns[1]).toHaveAccessibleName(/₹10/);

    await user.click(screen.getByRole('button', { name: /Spent this month/ }));
    expect(onNavigate).toHaveBeenCalledWith('money');
  });

  it('formats and classifies chart values', () => {
    expect(niceCeiling(4500)).toBe(5000);
    expect(niceCeiling(130)).toBe(150);
    expect(niceCeiling(2240)).toBe(2500);
    expect(niceCeiling(640)).toBe(800);
    expect(niceCeiling(0)).toBe(1);
    expect(budgetStatus(79)).toBe('good');
    expect(budgetStatus(80)).toBe('warning');
    expect(budgetStatus(100)).toBe('critical');
    expect(wholeMoney(45000, 'INR')).toContain('450');
  });
});

describe('navigation', () => {
  it('has five tabs and groups related screens', async () => {
    const onNavigate = vi.fn();
    const user = userEvent.setup();
    render(
      <MiniAppShell activeScreen="notes" onNavigate={onNavigate}>
        <p>content</p>
      </MiniAppShell>,
    );
    const nav = screen.getByRole('navigation', { name: 'Mini App sections' });
    expect(within(nav).getAllByRole('button')).toHaveLength(5);
    expect(within(nav).getByRole('button', { name: 'Open Journal' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    await user.click(screen.getByRole('button', { name: 'Open Work' }));
    expect(onNavigate).toHaveBeenCalledWith('work');
    await user.click(within(nav).getByRole('button', { name: 'Open Plan' }));
    expect(onNavigate).toHaveBeenCalledWith('reminders');
    expect(tabFor('account').id).toBe('more');
  });
});
