import type { HomepageCategoryIcon as IconName } from '@/config/homepage';

const paths: Record<IconName, React.ReactNode> = {
  computer: (
    <>
      <rect x="3" y="4" width="18" height="13" rx="2" />
      <path d="M8 21h8M12 17v4" />
    </>
  ),
  mobile: (
    <>
      <rect x="7" y="2" width="10" height="20" rx="2" />
      <path d="M11 18h2" />
    </>
  ),
  network: (
    <>
      <rect x="8" y="3" width="8" height="6" rx="1" />
      <rect x="2" y="15" width="7" height="6" rx="1" />
      <rect x="15" y="15" width="7" height="6" rx="1" />
      <path d="M12 9v3M5.5 15v-3h13v3" />
    </>
  ),
  security: (
    <>
      <path d="M4 8.5 12 4l8 4.5V16c0 3-3.4 5.3-8 6-4.6-.7-8-3-8-6Z" />
      <circle cx="12" cy="11" r="2.5" />
    </>
  ),
  media: (
    <>
      <rect x="3" y="5" width="14" height="14" rx="2" />
      <path d="m17 10 4-2v8l-4-2" />
    </>
  ),
  power: (
    <>
      <path d="M13 2 5 14h6l-1 8 8-12h-6Z" />
    </>
  ),
  office: (
    <>
      <rect x="4" y="4" width="16" height="16" rx="2" />
      <path d="M8 9h8M8 13h8M8 17h5" />
    </>
  ),
  grid: (
    <>
      <rect x="3" y="3" width="7" height="7" rx="1" />
      <rect x="14" y="3" width="7" height="7" rx="1" />
      <rect x="3" y="14" width="7" height="7" rx="1" />
      <rect x="14" y="14" width="7" height="7" rx="1" />
    </>
  ),
  toys: (
    <>
      <rect x="4" y="4" width="8" height="8" rx="1" />
      <rect x="14" y="4" width="8" height="8" rx="1" />
      <rect x="4" y="14" width="8" height="8" rx="1" />
      <rect x="14" y="14" width="8" height="8" rx="1" />
      <circle cx="8" cy="8" r="2" />
      <circle cx="18" cy="18" r="2" />
    </>
  ),
};

export default function CategoryIcon({ name, className = '' }: { name: IconName; className?: string }) {
  return (
    <svg
      aria-hidden="true"
      className={className}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      {paths[name]}
    </svg>
  );
}
