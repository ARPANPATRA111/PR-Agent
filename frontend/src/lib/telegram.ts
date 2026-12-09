'use client';

import { useEffect, useRef } from 'react';

type Haptic = 'selection' | 'success' | 'warning' | 'error' | 'tap';

/** Native Telegram haptics; silently does nothing outside Telegram. */
export function haptic(kind: Haptic): void {
  const feedback =
    typeof window === 'undefined'
      ? undefined
      : window.Telegram?.WebApp?.HapticFeedback;
  if (!feedback) return;
  try {
    if (kind === 'selection') feedback.selectionChanged();
    else if (kind === 'tap') feedback.impactOccurred('light');
    else feedback.notificationOccurred(kind);
  } catch {
    // Older Telegram clients lack some methods; haptics are decorative.
  }
}

/** Show Telegram's own back button while `visible`, calling `onBack`. */
export function useTelegramBackButton(visible: boolean, onBack: () => void) {
  const handler = useRef(onBack);
  useEffect(() => {
    handler.current = onBack;
  }, [onBack]);

  useEffect(() => {
    const button = window.Telegram?.WebApp?.BackButton;
    if (!button) return;
    const listener = () => handler.current();
    if (visible) {
      button.onClick(listener);
      button.show();
    } else {
      button.hide();
    }
    return () => {
      button.offClick(listener);
    };
  }, [visible]);
}
