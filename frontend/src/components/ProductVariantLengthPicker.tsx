'use client';

import { Link } from '@/i18n/navigation';
import { useTranslations } from 'next-intl';

export type VariationMember = {
  product_id: number;
  slug: string;
  sku?: string;
  price: number;
  stock_status: string;
  label?: string | null;
  is_main?: boolean;
};

type VariationGroup = {
  id: number;
  name: string;
  option_name: string;
  members: VariationMember[];
};

interface Props {
  currentSlug: string;
  group: VariationGroup;
}

/**
 * Length (or other variant-axis) picker for grouped products.
 * Each option links to the variant's canonical product URL.
 */
export default function ProductVariantLengthPicker({ currentSlug, group }: Props) {
  const t = useTranslations('product');

  if (!group?.members?.length || group.members.length < 2) {
    return null;
  }

  const optionLabel = group.option_name || t('variantLength');

  return (
    <div className="mb-4">
      <div className="text-sm font-medium text-gray-700 mb-2">{optionLabel}</div>
      <div className="flex flex-wrap gap-2">
        {group.members.map((member) => {
          const active = member.slug === currentSlug;
          const label = member.label || member.sku || member.slug;
          const out = member.stock_status !== 'in_stock';
          const base =
            'min-w-[3.5rem] px-3 py-2 text-sm rounded-md border text-center transition-colors';
          const classes = active
            ? `${base} border-blue-600 bg-blue-50 text-blue-800 font-semibold`
            : out
              ? `${base} border-gray-200 text-gray-400 hover:border-gray-300`
              : `${base} border-gray-300 text-gray-800 hover:border-blue-400`;

          return (
            <Link
              key={member.product_id}
              href={`/product/${member.slug}`}
              className={classes}
              aria-current={active ? 'true' : undefined}
            >
              {label}
            </Link>
          );
        })}
      </div>
    </div>
  );
}
