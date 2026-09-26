import Image from 'next/image';
import { Link } from '@/i18n/navigation';
import type { HomepageCategoryIcon } from '@/config/homepage';
import CategoryIcon from '@/components/HomepageCategoryIcon';

export interface HomepageCategoryCardItem {
  categoryId: number;
  href: string;
  label: string;
  icon: HomepageCategoryIcon;
  image?: string;
}

export default function HomepageCategoryCards({ items }: { items: HomepageCategoryCardItem[] }) {
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
      {items.map((item, index) => (
        <Link
          key={item.categoryId}
          href={item.href}
          data-category-id={item.categoryId}
          className="card group relative flex min-h-44 flex-col overflow-hidden rounded-2xl transition duration-300 hover:-translate-y-0.5 hover:border-blue-300 hover:shadow-md focus:outline-none focus:ring-2 focus:ring-blue-500 sm:min-h-56"
        >
          {item.image ? (
            <>
              <div className="relative min-h-0 flex-1 overflow-hidden">
                <Image
                  src={item.image}
                  alt=""
                  fill
                  // Hero art is a placeholder for now, so the first category
                  // image is the largest paint above the fold.
                  priority={index === 0}
                  sizes="(min-width: 1024px) 25vw, (min-width: 640px) 33vw, 50vw"
                  unoptimized={item.image.startsWith('http')}
                  className="object-cover transition duration-500 group-hover:scale-105"
                />
              </div>
              {/* Scrim keeps the category name readable over any artwork. */}
              <div className="pointer-events-none absolute inset-x-0 bottom-0 h-24 bg-gradient-to-t from-white via-white/90 to-transparent" />
            </>
          ) : (
            <>
              <div className="absolute inset-0 bg-blue-50" />
              <div className="absolute -bottom-8 -right-6 h-28 w-28 rounded-full border border-blue-100" />
            </>
          )}
          <div className="relative mt-auto flex items-end justify-between gap-2 p-4 sm:p-5">
            <span className="flex min-w-0 items-center gap-2">
              {!item.image ? (
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-blue-600 text-white">
                  <CategoryIcon name={item.icon} className="h-4 w-4" />
                </span>
              ) : null}
              <span className="text-sm font-semibold leading-5 text-gray-900 sm:text-base">{item.label}</span>
            </span>
            <span
              aria-hidden="true"
              className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-white text-blue-600 shadow-sm transition group-hover:bg-blue-600 group-hover:text-white"
            >
              →
            </span>
          </div>
        </Link>
      ))}
    </div>
  );
}
