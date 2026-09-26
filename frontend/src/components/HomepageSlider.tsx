'use client';

import Image from 'next/image';
import { useCallback, useEffect, useState } from 'react';
import { useTranslations } from 'next-intl';
import { Link } from '@/i18n/navigation';

export interface HomepageSlide {
  id: number;
  image?: string | null;
  title: string | null;
  subtitle: string | null;
  button_text: string | null;
  url: string;
  sort_order?: number;
}

const AUTO_INTERVAL = 6000;

export default function HomepageSlider({ slides }: { slides: HomepageSlide[] }) {
  const t = useTranslations('home');
  const [current, setCurrent] = useState(0);
  const [paused, setPaused] = useState(false);

  const next = useCallback(
    () => setCurrent((position) => (position + 1) % slides.length),
    [slides.length],
  );
  const previous = useCallback(
    () => setCurrent((position) => (position - 1 + slides.length) % slides.length),
    [slides.length],
  );

  useEffect(() => {
    if (paused || slides.length <= 1) return;
    const timer = window.setInterval(next, AUTO_INTERVAL);
    return () => window.clearInterval(timer);
  }, [next, paused, slides.length]);

  if (slides.length === 0) return null;

  return (
    <section
      aria-label={t('heroTitle')}
      className="group relative min-h-[320px] overflow-hidden rounded-2xl bg-blue-700 shadow-sm sm:min-h-[380px] lg:aspect-[5/2] lg:min-h-[360px] lg:max-h-[420px]"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocusCapture={() => setPaused(true)}
      onBlurCapture={() => setPaused(false)}
    >
      <div className="absolute inset-0 bg-gradient-to-br from-blue-700 via-blue-600 to-blue-800" />

      {slides.map((slide, index) => (
        <article
          key={slide.id}
          aria-hidden={index !== current}
          className={`absolute inset-0 transition-opacity duration-700 ${index === current ? 'opacity-100' : 'pointer-events-none opacity-0'}`}
        >
          {slide.image ? (
            <Image
              src={slide.image}
              alt={slide.title || ''}
              fill
              priority={index === 0}
              unoptimized={slide.image.startsWith('http')}
              sizes="(min-width: 1024px) 976px, (min-width: 768px) 70vw, 100vw"
              className="object-cover"
            />
          ) : null}
          <div className="absolute inset-0 bg-gradient-to-r from-blue-900/85 via-blue-900/55 to-blue-900/20" />
          <div className="relative z-10 flex min-h-[320px] max-w-2xl flex-col justify-end p-6 pb-16 text-white sm:min-h-[380px] sm:p-10 lg:min-h-[360px] lg:p-12">
            <span className="mb-4 w-fit rounded-full border border-white/30 bg-white/15 px-3 py-1 text-[11px] font-semibold uppercase tracking-[0.18em] text-white">
              {t('heroEyebrow')}
            </span>
            {slide.title ? (
              <h2 className="max-w-xl text-3xl font-bold leading-tight tracking-tight sm:text-4xl lg:text-5xl">
                {slide.title}
              </h2>
            ) : null}
            {slide.subtitle ? (
              <p className="mt-4 max-w-xl text-sm leading-6 text-blue-50 sm:text-base lg:text-lg">
                {slide.subtitle}
              </p>
            ) : null}
            {slide.button_text ? (
              <Link
                href={slide.url}
                tabIndex={index === current ? 0 : -1}
                className="mt-7 inline-flex w-fit items-center gap-2 rounded-lg bg-white px-5 py-3 text-sm font-semibold text-blue-700 transition hover:bg-blue-50 focus:outline-none focus:ring-2 focus:ring-white"
              >
                {slide.button_text}
                <span aria-hidden="true">→</span>
              </Link>
            ) : null}
          </div>
        </article>
      ))}

      {slides.length > 1 ? (
        <>
          <button
            type="button"
            onClick={previous}
            aria-label={t('previousSlide')}
            className="absolute left-4 top-1/2 z-20 hidden h-10 w-10 -translate-y-1/2 items-center justify-center rounded-full border border-white/40 bg-blue-900/40 text-white transition hover:bg-white hover:text-blue-700 focus:outline-none focus:ring-2 focus:ring-white sm:flex"
          >
            <span aria-hidden="true">‹</span>
          </button>
          <button
            type="button"
            onClick={next}
            aria-label={t('nextSlide')}
            className="absolute right-4 top-1/2 z-20 hidden h-10 w-10 -translate-y-1/2 items-center justify-center rounded-full border border-white/40 bg-blue-900/40 text-white transition hover:bg-white hover:text-blue-700 focus:outline-none focus:ring-2 focus:ring-white sm:flex"
          >
            <span aria-hidden="true">›</span>
          </button>
          <div className="absolute bottom-5 right-6 z-20 flex gap-2">
            {slides.map((slide, index) => (
              <button
                key={slide.id}
                type="button"
                onClick={() => setCurrent(index)}
                aria-label={t('goToSlide', { number: index + 1 })}
                aria-current={index === current}
                className={`h-2.5 rounded-full transition-all focus:outline-none focus:ring-2 focus:ring-white ${index === current ? 'w-7 bg-white' : 'w-2.5 bg-white/45 hover:bg-white/75'}`}
              />
            ))}
          </div>
        </>
      ) : null}
    </section>
  );
}
