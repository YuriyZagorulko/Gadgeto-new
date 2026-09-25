import Image from 'next/image';

export interface HomepageBrand {
  id: number;
  name: string;
  slug: string;
  logo?: string | null;
  product_count: number;
}

export default function HomepagePopularBrands({ brands }: { brands: HomepageBrand[] }) {
  if (brands.length === 0) return null;

  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
      {brands.map((brand) => (
        <div
          key={brand.id}
          className="flex min-h-24 items-center justify-center rounded-2xl border border-slate-200 bg-white px-4 py-5 text-center shadow-sm"
        >
          {brand.logo ? (
            <Image
              src={brand.logo}
              alt=""
              width={64}
              height={64}
              sizes="64px"
              unoptimized={brand.logo.startsWith('http')}
              className="h-12 w-12 object-contain"
            />
          ) : (
            <span className="text-sm font-bold tracking-tight text-slate-800 sm:text-base">{brand.name}</span>
          )}
        </div>
      ))}
    </div>
  );
}
