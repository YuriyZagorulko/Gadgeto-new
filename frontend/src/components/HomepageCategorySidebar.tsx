'use client';

import { useState } from 'react';
import { Link } from '@/i18n/navigation';

interface Category {
  id: number;
  name: string;
  slug: string;
  parent_id: number | null;
  product_count: number;
  seo_title?: string;
  children?: Category[];
}

function CategoryIcon({ slug }: { slug: string }) {
  const common = 'h-4 w-4 shrink-0';
  switch (slug) {
    case 'комп-ютери':
      return (
        <svg className={common} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="2" y="3" width="20" height="14" rx="2" /><path d="M8 21h8M12 17v4" />
        </svg>
      );
    case 'телефонія':
      return (
        <svg className={common} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="5" y="2" width="14" height="20" rx="2" /><path d="M12 18h.01" />
        </svg>
      );
    case 'мережеве-обладнання':
      return (
        <svg className={common} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="2" y="14" width="6" height="6" rx="1" /><rect x="16" y="14" width="6" height="6" rx="1" /><rect x="9" y="3" width="6" height="6" rx="1" /><path d="M12 9v3M12 12H5v2M12 12h7v2" />
        </svg>
      );
    case 'офісна-техніка':
      return (
        <svg className={common} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3" y="4" width="18" height="12" rx="2" /><path d="M3 16h18v2a2 2 0 01-2 2H5a2 2 0 01-2-2v-2z" /><path d="M7 8h4M7 11h8" />
        </svg>
      );
    case 'monitory-b0870bab':
    case 'монітори':
      return (
        <svg className={common} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="2" y="3" width="20" height="14" rx="2" /><path d="M8 21h8M12 17v4" />
        </svg>
      );
    case 'інше':
      return (
        <svg className={common} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <rect x="3" y="3" width="7" height="7" rx="1" /><rect x="14" y="3" width="7" height="7" rx="1" /><rect x="3" y="14" width="7" height="7" rx="1" /><rect x="14" y="14" width="7" height="7" rx="1" />
        </svg>
      );
    default:
      return (
        <svg className={common} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M21 16V8a2 2 0 00-1-1.732l-7-4a2 2 0 00-2 0l-7 4A2 2 0 003 8v8a2 2 0 001 1.732l7 4a2 2 0 002 0l7-4A2 2 0 0021 16z" />
        </svg>
      );
  }
}

function Chevron({ open }: { open: boolean }) {
  return (
    <svg
      className={`h-3.5 w-3.5 shrink-0 text-gray-400 transition-transform duration-200 ${open ? 'rotate-90' : ''}`}
      fill="none" stroke="currentColor" strokeWidth="2" viewBox="0 0 24 24"
    >
      <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
    </svg>
  );
}

function RootCategory({ category }: { category: Category }) {
  const [expanded, setExpanded] = useState(false);
  const hasChildren = (category.children?.length ?? 0) > 0;

  return (
    <li className="border-b border-gray-100 last:border-b-0">
      <div className="flex items-center gap-1.5">
        {hasChildren ? (
          <button
            type="button"
            onClick={() => setExpanded((v) => !v)}
            className="shrink-0 p-1 -ml-1 rounded text-gray-400 hover:text-gray-700 hover:bg-gray-100 transition"
            aria-expanded={expanded}
            aria-label={expanded ? 'Згорнути' : 'Розгорнути'}
          >
            <Chevron open={expanded} />
          </button>
        ) : (
          <span className="w-6 shrink-0" />
        )}
        <Link
          href={`/catalog/${category.slug}`}
          className="flex-1 flex items-center gap-1.5 py-2 text-sm text-gray-800 hover:text-blue-700 transition rounded"
        >
          <CategoryIcon slug={category.slug} />
          <span className="truncate">{category.name}</span>
          {category.product_count > 0 && (
            <span className="ml-auto text-[11px] text-gray-400 tabular-nums">{category.product_count}</span>
          )}
        </Link>
      </div>

      {expanded && hasChildren && (
        <ul className="ml-7 mb-1 space-y-0.5 border-l border-gray-200 pl-2">
          {category.children!.map((child) => (
            <li key={child.id}>
              <Link
                href={`/catalog/${child.slug}`}
                className="flex items-center justify-between py-1 px-2 text-[13px] text-gray-600 hover:text-blue-700 hover:bg-blue-50 rounded transition"
              >
                <span className="truncate">{child.name}</span>
                {child.product_count > 0 && (
                  <span className="ml-2 text-[11px] text-gray-400 tabular-nums shrink-0">{child.product_count}</span>
                )}
              </Link>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

export default function HomepageCategorySidebar({ categories }: { categories: Category[] }) {
  if (categories.length === 0) return null;

  return (
    <aside className="hidden md:flex w-64 shrink-0 flex-col bg-white rounded-lg border border-gray-200 shadow-sm">
      <div className="px-3 py-2.5 border-b border-gray-100">
        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-gray-500">Категорії товарів</h3>
      </div>
      <ul className="flex-1 overflow-y-auto py-1 px-1.5 max-h-[calc(100vh-12rem)]">
        {categories.map((cat) => (
          <RootCategory key={cat.id} category={cat} />
        ))}
      </ul>
      <div className="px-3 py-2 border-t border-gray-100">
        <Link href="/catalog" className="text-xs text-blue-600 hover:text-blue-800 hover:underline font-medium">
          Усі категорії →
        </Link>
      </div>
    </aside>
  );
}
