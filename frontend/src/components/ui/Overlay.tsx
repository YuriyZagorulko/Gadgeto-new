'use client';

import { clsx } from 'clsx';
import Loader from './Loader';

interface OverlayProps {
  /** Whether the overlay is visible */
  isOpen: boolean;
  /** Text shown under the spinner */
  text?: string;
  /** `scoped` covers the nearest positioned ancestor; `fullscreen` covers the viewport */
  variant?: 'scoped' | 'fullscreen';
  /** Extra classes for the overlay container */
  className?: string;
}

export default function Overlay({
  isOpen,
  text = 'Завантажуємо товари…',
  variant = 'fullscreen',
  className = '',
}: OverlayProps) {
  if (!isOpen) return null;

  return (
    <div
      className={clsx(
        'z-50 flex items-center justify-center bg-black/20 backdrop-blur-sm',
        variant === 'scoped' ? 'absolute inset-0' : 'fixed inset-0',
        className,
      )}
      role="status"
      aria-label={text}
      aria-busy="true"
    >
      <Loader size="lg" text={text} inline />
    </div>
  );
}