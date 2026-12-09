'use client';

import {
  ChevronRight,
  Download,
  FileText,
  MessageSquareText,
  Settings,
  ShieldCheck,
  Trash2,
  Utensils,
} from 'lucide-react';
import type { ComponentType } from 'react';

import type { ScreenName } from '@/lib/public-types';
import { haptic } from '@/lib/telegram';
import { ScreenHeading } from '../screen-kit';

type Icon = ComponentType<{ className?: string; 'aria-hidden'?: boolean }>;

const destinations: Array<{
  screen: ScreenName;
  label: string;
  detail: string;
  icon: Icon;
}> = [
  {
    screen: 'nutrition',
    label: 'Nutrition',
    detail: 'Meals, calories and protein',
    icon: Utensils,
  },
  {
    screen: 'vault',
    label: 'Vault',
    detail: 'Encrypted private facts',
    icon: ShieldCheck,
  },
  {
    screen: 'settings',
    label: 'Settings',
    detail: 'Timezone, Sunday summary, targets',
    icon: Settings,
  },
  {
    screen: 'export',
    label: 'Export',
    detail: 'Download everything held about you',
    icon: Download,
  },
  {
    screen: 'account',
    label: 'Delete account',
    detail: 'Permanently erase your data',
    icon: Trash2,
  },
];

const rowClassName =
  'flex min-h-14 w-full items-center gap-3 rounded-xl border bg-card px-4 py-3 text-left shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

export function MoreScreen({
  onNavigate,
}: {
  onNavigate: (screen: ScreenName) => void;
}) {
  return (
    <>
      <ScreenHeading
        title="More"
        description="Everything else, plus your privacy controls."
      />
      <ul className="space-y-2">
        {destinations.map(({ screen, label, detail, icon: Icon }) => (
          <li key={screen}>
            <button
              type="button"
              aria-label={`Open ${label}`}
              onClick={() => {
                haptic('selection');
                onNavigate(screen);
              }}
              className={rowClassName}
            >
              <Icon className="h-5 w-5 shrink-0 text-primary" aria-hidden />
              <span className="min-w-0 flex-1">
                <span className="block font-medium">{label}</span>
                <span className="block truncate text-xs text-muted-foreground">
                  {detail}
                </span>
              </span>
              <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />
            </button>
          </li>
        ))}
      </ul>

      <div className="mt-6 space-y-2">
        <div className={`${rowClassName} cursor-default`}>
          <MessageSquareText className="h-5 w-5 shrink-0 text-primary" aria-hidden />
          <span className="min-w-0 flex-1 text-sm">
            Ideas or problems? Send <code>/feedback</code> followed by your
            message in the chat.
          </span>
        </div>
        <div className="flex gap-4 px-1 text-sm text-muted-foreground">
          <a href="/privacy" className="inline-flex items-center gap-1 underline">
            <FileText className="h-4 w-4" aria-hidden />
            Privacy notice
          </a>
          <a href="/terms.html" className="inline-flex items-center gap-1 underline">
            <FileText className="h-4 w-4" aria-hidden />
            Terms of use
          </a>
        </div>
      </div>
    </>
  );
}
