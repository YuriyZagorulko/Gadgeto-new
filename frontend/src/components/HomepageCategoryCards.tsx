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
      {items.map((item) => (
        <Link
          key={item.categoryId}
          href={item.href}
          data-category-id={item.categoryId}
          className="group relative min-h-40 overflow-hidden rounded-2xl bg-slate-950 p-4 text-white shadow-sm transition duration-300 hover:-translate-y-1 hover:bg-slate-900 hover:shadow-xl hover:shadow-slate-950/15 focus:outline-none focus:ring-2 focus:ring-blue-500 focus:ring-offset-2 sm:min-h-48 sm:p-5"
        >
          {item.image ? (
            <Image
              src={item.image}
              alt=""
              fill
              sizes="(min-width: 1024px) 25vw, (min-width: 640px) 33vw, 50vw"
              unoptimized={item.image.startsWith('http')}
              className="object-cover opacity-55 transition duration-500 group-hover:scale-105 group-hover:opacity-70"
            />
          ) : (
            <div className="absolute inset-0 bg-[radial-gradient(circle_at_78%_18%,rgba(37,99,235,0.58),transparent_38%),radial-gradient(circle_at_15%_90%,rgba(14,165,233,0.22),transparent_42%)]" />
          )}
          <div className="absolute -bottom-8 -right-6 h-28 w-28 rounded-full border border-white/10" />
          <div className="relative flex h-full flex-col justify-between gap-8">
            <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-white/15 bg-white/10 text-blue-200 backdrop-blur transition group-hover:scale-105 group-hover:text-white">
              <CategoryIcon name={item.icon} className="h-5 w-5" />
            </span>
            <div className="flex items-end justify-between gap-2">
              <span className="text-sm font-semibold leading-5 sm:text-base">{item.label}</span>
              <span aria-hidden="true" className="shrink-0 text-blue-300 transition group-hover:translate-x-1">→</span>
            </div>
          </div>
        </Link>
      ))}
    </div>
  );
}
