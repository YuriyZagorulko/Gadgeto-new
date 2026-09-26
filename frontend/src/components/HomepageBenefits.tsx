export interface HomepageBenefit {
  title: string;
  text: string;
  icon: 'shield' | 'truck' | 'payment' | 'support';
}

const icons = {
  shield: <path d="M12 3 5 6v5c0 4.5 2.8 8.2 7 10 4.2-1.8 7-5.5 7-10V6l-7-3Zm-3 9 2 2 4-4" />,
  truck: <><path d="M3 6h11v10H3zM14 10h4l3 3v3h-7z" /><circle cx="7" cy="18" r="2" /><circle cx="18" cy="18" r="2" /></>,
  payment: <><rect x="3" y="5" width="18" height="14" rx="2" /><path d="M3 10h18M7 15h4" /></>,
  support: <><path d="M4 13a8 8 0 0 1 16 0" /><rect x="3" y="12" width="4" height="7" rx="2" /><rect x="17" y="12" width="4" height="7" rx="2" /><path d="M20 19c0 1-1.5 2-4 2h-3" /></>,
};

export default function HomepageBenefits({ benefits }: { benefits: HomepageBenefit[] }) {
  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {benefits.map((benefit) => (
        <article key={benefit.title} className="rounded-2xl border border-gray-200 bg-white p-5 shadow-sm">
          <span className="mb-4 flex h-10 w-10 items-center justify-center rounded-xl bg-blue-50 text-blue-600">
            <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="h-5 w-5">
              {icons[benefit.icon]}
            </svg>
          </span>
          <h3 className="font-semibold text-gray-800">{benefit.title}</h3>
          <p className="mt-2 text-sm leading-6 text-gray-600">{benefit.text}</p>
        </article>
      ))}
    </div>
  );
}
