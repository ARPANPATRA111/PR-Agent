'use client';

import {
  BookOpen,
  CalendarClock,
  Home,
  LayoutGrid,
  NotebookPen,
  ReceiptIndianRupee,
} from 'lucide-react';
import type { ComponentType, ReactNode } from 'react';

import type { ScreenName } from '@/lib/public-types';
import { useAuth } from '@/lib/auth';
import { haptic } from '@/lib/telegram';

type TabId = 'home' | 'journal' | 'money' | 'plan' | 'more';

interface Tab {
  id: TabId;
  label: string;
  icon: ComponentType<{ className?: string; 'aria-hidden'?: boolean }>;
  screens: ScreenName[];
}

/** Five tabs; related screens share a tab and switch with a segmented control. */
export const tabs: Tab[] = [
  { id: 'home', label: 'Home', icon: Home, screens: ['home'] },
  { id: 'journal', label: 'Journal', icon: NotebookPen, screens: ['work', 'notes'] },
  { id: 'money', label: 'Money', icon: ReceiptIndianRupee, screens: ['money'] },
  { id: 'plan', label: 'Plan', icon: CalendarClock, screens: ['reminders', 'goals'] },
  {
    id: 'more',
    label: 'More',
    icon: LayoutGrid,
    screens: ['more', 'nutrition', 'vault', 'settings', 'export', 'account'],
  },
];

const segments: Partial<Record<TabId, Array<{ screen: ScreenName; label: string }>>> = {
  journal: [
    { screen: 'work', label: 'Work' },
    { screen: 'notes', label: 'Notes' },
  ],
  plan: [
    { screen: 'reminders', label: 'Reminders' },
    { screen: 'goals', label: 'Goals' },
  ],
};

export function tabFor(screen: ScreenName): Tab {
  return tabs.find((tab) => tab.screens.includes(screen)) ?? tabs[0];
}

export function MiniAppShell({
  activeScreen,
  onNavigate,
  children,
}: {
  activeScreen: ScreenName;
  onNavigate: (screen: ScreenName) => void;
  children: ReactNode;
}) {
  const { user } = useAuth();
  const activeTab = tabFor(activeScreen);
  const segmentItems = segments[activeTab.id];

  const go = (screen: ScreenName) => {
    if (screen === activeScreen) return;
    haptic('selection');
    onNavigate(screen);
  };

  return (
    <div className="min-h-dvh bg-background pb-24 text-foreground">
      <header className="sticky top-0 z-20 border-b bg-background/95 px-4 py-3 backdrop-blur">
        <div className="mx-auto flex w-full max-w-5xl items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="flex items-center gap-2 text-sm font-semibold">
              <BookOpen className="h-4 w-4 text-primary" aria-hidden />
              PR-Agent
            </p>
            <p className="truncate text-xs text-muted-foreground">
              {user?.first_name
                ? `Private workspace for ${user.first_name}`
                : 'Private Telegram workspace'}
            </p>
          </div>
        </div>
        {segmentItems ? (
          <div
            className="mx-auto mt-3 grid w-full max-w-5xl grid-cols-2 gap-1 rounded-xl bg-muted p-1"
            role="group"
            aria-label={`${activeTab.label} sections`}
          >
            {segmentItems.map(({ screen, label }) => {
              const selected = activeScreen === screen;
              return (
                <button
                  key={screen}
                  type="button"
                  onClick={() => go(screen)}
                  aria-pressed={selected}
                  aria-label={`Open ${label}`}
                  className={`min-h-10 rounded-lg text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                    selected
                      ? 'bg-background text-foreground shadow-sm'
                      : 'text-muted-foreground'
                  }`}
                >
                  {label}
                </button>
              );
            })}
          </div>
        ) : null}
      </header>

      <main id="main-content" className="mx-auto w-full max-w-5xl px-4 py-6">
        {children}
      </main>

      <nav
        aria-label="Mini App sections"
        className="fixed inset-x-0 bottom-0 z-30 border-t border-border bg-background shadow-[0_-10px_30px_rgba(15,23,42,0.14)]"
      >
        <div className="mx-auto grid max-w-5xl grid-cols-5 gap-1 bg-background px-2 pb-[max(0.5rem,env(safe-area-inset-bottom))] pt-2">
          {tabs.map(({ id, label, icon: Icon, screens }) => {
            const selected = activeTab.id === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => go(screens[0])}
                aria-current={selected ? 'page' : undefined}
                aria-label={`Open ${label}`}
                className={`flex min-h-12 flex-col items-center justify-center gap-1 rounded-xl px-1 text-[0.7rem] font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${
                  selected
                    ? 'bg-primary text-primary-foreground'
                    : 'text-muted-foreground hover:bg-muted'
                }`}
              >
                <Icon className="h-5 w-5" aria-hidden />
                {label}
              </button>
            );
          })}
        </div>
      </nav>
    </div>
  );
}
