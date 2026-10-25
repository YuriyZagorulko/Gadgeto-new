'use client';

import { useTranslations } from 'next-intl';
import { clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';

interface LoaderProps {
  /** Extra tailwind classes */
  className?: string;
  /** Size: sm | md | lg */
  size?: 'sm' | 'md' | 'lg';
  /** Visible text next to the spinner */
  text?: string;
  /** If true, the spinner is shown inline (compact) */
  inline?: boolean;
  /** aria-label for accessibility */
  ariaLabel?: string;
}

const SIZE_CLASSES: Record<string, { spinner: string; text: string }> = {
  sm: { spinner: 'h-4 w-4', text: 'text-xs' },
  md: { spinner: 'h-5 w-5', text: 'text-sm' },
  lg: { spinner: 'h-6 w-6', text: 'text-base' },
};

export default function Loader({
  className = '',
  size = 'md',
  text,
  inline = false,
  ariaLabel,
}: LoaderProps) {
  const t = useTranslations('common');
  const s = SIZE_CLASSES[size];
  const label = ariaLabel || text || t('loading');

  return (
    <span
      className={clsx(
        'inline-flex items-center gap-2 animate-pulse',
        inline ? '' : 'flex flex-col items-center justify-center gap-2',
        className,
      )}
      role="status"
      aria-label={label}
      aria-busy="true"
    >
      <svg
        className={clsx('animate-spin', s.spinner, 'text-gray-400 shrink-0')}
        fill="none"
        viewBox="0 0 24 24"
        aria-hidden="true"
      >
        <circle
          className="opacity-25"
          cx="12"
          cy="12"
          r="10"
          stroke="currentColor"
          strokeWidth="4"
        />
        <path
          className="opacity-75 fill-current"
          fill="currentColor"
          d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"
        />
      </svg>
      {text && (
        <span className={clsx(s.text, 'text-gray-500 font-medium')}>
          {text}
        </span>
      )}
    </span>
  );
}