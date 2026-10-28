'use client';

import { useCallback, useEffect, useRef, useState } from 'react';

export interface SearchableSelectOption {
  id: string | number;
  name: string;
}

interface SearchableSelectProps {
  options: SearchableSelectOption[];
  value: string | number | null;
  onChange: (id: string | number | null) => void;
  label?: string;
  placeholder?: string;
  emptyOptionLabel?: string;
  loading?: boolean;
  disabled?: boolean;
  onSearch?: (q: string) => void;
}

/**
 * Single-value searchable select (dropdown + type-to-filter).
 * Optional empty row maps to `null` (e.g. «за замовчуванням»).
 */
export default function SearchableSelect({
  options,
  value,
  onChange,
  label,
  placeholder = 'Оберіть…',
  emptyOptionLabel,
  loading = false,
  disabled = false,
  onSearch,
}: SearchableSelectProps) {
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  const containerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    const handler = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
        setSearch('');
        onSearch?.('');
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, [open, onSearch]);

  const filtered = onSearch
    ? options
    : search.trim()
      ? options.filter((o) => o.name.toLowerCase().includes(search.toLowerCase()))
      : options;

  const selectedOpt =
    value === null || value === undefined || value === ''
      ? null
      : options.find((o) => String(o.id) === String(value));

  const displayValue =
    value === null || value === undefined || value === ''
      ? emptyOptionLabel ?? placeholder
      : selectedOpt?.name ?? `#${value}`;

  const pick = useCallback(
    (id: string | number | null) => {
      onChange(id);
      setOpen(false);
      setSearch('');
      onSearch?.('');
    },
    [onChange, onSearch],
  );

  return (
    <div ref={containerRef} className="relative">
      {label && <label className="mb-1 block text-sm font-medium text-gray-700">{label}</label>}
      <button
        type="button"
        disabled={disabled}
        onClick={() => {
          if (disabled) return;
          setOpen((v) => !v);
          if (!open) setTimeout(() => inputRef.current?.focus(), 50);
        }}
        className="flex w-full items-center justify-between rounded-md border border-gray-300 bg-white px-3 py-2 text-left text-sm hover:border-gray-400 disabled:opacity-50"
      >
        <span className={value == null ? 'text-gray-500' : 'text-gray-900'}>{displayValue}</span>
        <span className="text-gray-400" aria-hidden>
          ▾
        </span>
      </button>

      {open && (
        <div className="absolute z-50 mt-1 w-full rounded-md border border-gray-200 bg-white shadow-lg">
          <div className="border-b border-gray-100 p-2">
            <input
              ref={inputRef}
              value={search}
              disabled={disabled}
              onChange={(e) => {
                setSearch(e.target.value);
                onSearch?.(e.target.value);
              }}
              placeholder="Пошук…"
              className="w-full rounded border border-gray-200 px-2 py-1.5 text-sm outline-none focus:border-blue-400"
            />
          </div>
          <div className="max-h-60 overflow-y-auto">
            {loading && <div className="px-3 py-2 text-xs text-gray-400">Завантаження…</div>}
            {!loading && emptyOptionLabel && (
              <button
                type="button"
                onClick={() => pick(null)}
                className={`w-full px-3 py-2 text-left text-sm hover:bg-blue-50 ${
                  value == null ? 'bg-blue-50 font-medium text-blue-800' : 'text-gray-700'
                }`}
              >
                {emptyOptionLabel}
              </button>
            )}
            {!loading && filtered.length === 0 && (
              <div className="px-3 py-2 text-xs text-gray-400">
                {search.trim() ? 'Немає результатів' : 'Немає даних'}
              </div>
            )}
            {!loading &&
              filtered.map((opt) => (
                <button
                  key={String(opt.id)}
                  type="button"
                  onClick={() => pick(opt.id)}
                  className={`w-full px-3 py-2 text-left text-sm hover:bg-blue-50 ${
                    String(opt.id) === String(value)
                      ? 'bg-blue-50 font-medium text-blue-800'
                      : 'text-gray-900'
                  }`}
                >
                  {opt.name}
                </button>
              ))}
          </div>
        </div>
      )}
    </div>
  );
}
