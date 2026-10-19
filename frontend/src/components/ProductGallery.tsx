'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslations } from 'next-intl';
import { ProductImageEmptyPanel, ProductImageView } from '@/components/ProductImage';

export interface ProductGalleryImage {
  id: number;
  url: string;
  sort_order?: number;
  is_primary?: boolean;
}

interface ProductGalleryProps {
  images: ProductGalleryImage[];
  alt: string;
}

const SWIPE_THRESHOLD = 50;

export default function ProductGallery({ images, alt }: ProductGalleryProps) {
  const t = useTranslations('product');

  const count = images.length;

  // Single source of truth for the gallery:
  // images[] -> activeIndex -> main image / thumbnails / lightbox
  const [activeIndex, setActiveIndex] = useState(0);
  const [lightboxOpen, setLightboxOpen] = useState(false);

  const overlayRef = useRef<HTMLDivElement>(null);
  const mainButtonRef = useRef<HTMLButtonElement>(null);
  const touchStartX = useRef<number | null>(null);

  // Keep activeIndex inside bounds if the image list changes
  useEffect(() => {
    setActiveIndex((i) => (i >= count ? 0 : i));
    if (count === 0) setLightboxOpen(false);
  }, [count]);

  const goPrev = useCallback(() => {
    setActiveIndex((i) => (i - 1 + count) % count);
  }, [count]);

  const goNext = useCallback(() => {
    setActiveIndex((i) => (i + 1) % count);
  }, [count]);

  const closeLightbox = useCallback(() => {
    setLightboxOpen(false);
    mainButtonRef.current?.focus();
  }, []);

  const openLightbox = useCallback(() => {
    if (count === 0) return;
    setLightboxOpen(true);
  }, [count]);

  // Lightbox keyboard navigation: Esc closes, arrows navigate
  useEffect(() => {
    if (!lightboxOpen) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') closeLightbox();
      else if (e.key === 'ArrowLeft') goPrev();
      else if (e.key === 'ArrowRight') goNext();
    };
    document.addEventListener('keydown', handler);
    return () => document.removeEventListener('keydown', handler);
  }, [lightboxOpen, closeLightbox, goPrev, goNext]);

  // Prevent body scroll while the lightbox is open
  useEffect(() => {
    if (!lightboxOpen) return;
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.body.style.overflow = previous; };
  }, [lightboxOpen]);

  // Close when clicking outside the image
  const handleOverlayClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (e.target === overlayRef.current) closeLightbox();
  };

  // Touch swipe navigation (mobile)
  const handleTouchStart = (e: React.TouchEvent) => {
    touchStartX.current = e.touches[0]?.clientX ?? null;
  };

  const handleTouchEnd = (e: React.TouchEvent) => {
    if (touchStartX.current === null || count < 2) return;
    const endX = e.changedTouches[0]?.clientX ?? touchStartX.current;
    const deltaX = endX - touchStartX.current;
    touchStartX.current = null;
    if (Math.abs(deltaX) < SWIPE_THRESHOLD) return;
    if (deltaX > 0) goPrev();
    else goNext();
  };

  if (count === 0) {
    return <ProductImageEmptyPanel />;
  }

  const activeImage = images[activeIndex] ?? images[0];

  return (
    <div>
      {/* Main image — click opens the lightbox on the currently selected image */}
      <button
        ref={mainButtonRef}
        type="button"
        onClick={openLightbox}
        aria-label={t('gallery.openLightbox')}
        className="group relative block w-full aspect-square bg-gray-100 rounded-lg overflow-hidden cursor-zoom-in"
      >
        <ProductImageView
          key={activeImage.url}
          src={activeImage.url}
          alt={alt}
          fit="contain"
        />
        <span className="pointer-events-none absolute bottom-2 right-2 rounded-full bg-white/80 p-1.5 text-gray-600 opacity-0 transition group-hover:opacity-100">
          <svg xmlns="http://www.w3.org/2000/svg" className="h-5 w-5" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
            <path fillRule="evenodd" d="M9 3.5a5.5 5.5 0 100 11 5.5 5.5 0 000-11zM2 9a7 7 0 1112.452 4.391l3.328 3.329a.75.75 0 11-1.06 1.06l-3.329-3.328A7 7 0 012 9z" clipRule="evenodd" />
          </svg>
        </span>
      </button>

      {/* Thumbnails — each one selects the active image */}
      {count > 1 && (
        <div
          className="flex gap-2 mt-2 overflow-x-auto"
          role="group"
          aria-label={t('gallery.thumbnails')}
        >
          {images.map((img, index) => (
            <button
              key={img.id}
              type="button"
              onClick={() => setActiveIndex(index)}
              aria-label={t('gallery.thumbnail', { index: index + 1 })}
              aria-current={index === activeIndex ? 'true' : undefined}
              className={`w-16 h-16 flex-shrink-0 rounded border-2 overflow-hidden transition ${
                index === activeIndex
                  ? 'border-blue-500'
                  : 'border-transparent hover:border-gray-300'
              }`}
            >
              <ProductImageView
                key={img.url}
                src={img.url}
                alt=""
                fit="cover"
                compact
                showLabel={false}
              />
            </button>
          ))}
        </div>
      )}

      {/* Lightbox */}
      {lightboxOpen && (
        <div
          ref={overlayRef}
          onClick={handleOverlayClick}
          role="dialog"
          aria-modal="true"
          aria-label={t('gallery.lightboxLabel', { index: activeIndex + 1, total: count })}
          className="fixed inset-0 z-[110] bg-black/90"
          onTouchStart={handleTouchStart}
          onTouchEnd={handleTouchEnd}
        >
          <button
            type="button"
            onClick={closeLightbox}
            aria-label={t('gallery.closeLightbox')}
            className="absolute top-3 right-3 z-10 rounded-full bg-white/10 p-2 text-white transition hover:bg-white/20"
          >
            <svg xmlns="http://www.w3.org/2000/svg" className="h-6 w-6" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
              <path fillRule="evenodd" d="M4.293 4.293a1 1 0 011.414 0L10 8.586l4.293-4.293a1 1 0 111.414 1.414L11.414 10l4.293 4.293a1 1 0 01-1.414 1.414L10 11.414l-4.293 4.293a1 1 0 01-1.414-1.414L8.586 10 4.293 5.707a1 1 0 010-1.414z" clipRule="evenodd" />
            </svg>
          </button>

          {count > 1 && (
            <button
              type="button"
              onClick={goPrev}
              aria-label={t('gallery.previousImage')}
              className="absolute left-2 top-1/2 z-10 -translate-y-1/2 rounded-full bg-white/10 p-2 text-white transition hover:bg-white/20 sm:left-4"
            >
              <svg xmlns="http://www.w3.org/2000/svg" className="h-7 w-7" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
                <path fillRule="evenodd" d="M12.707 5.293a1 1 0 010 1.414L9.414 10l3.293 3.293a1 1 0 01-1.414 1.414l-4-4a1 1 0 010-1.414l4-4a1 1 0 011.414 0z" clipRule="evenodd" />
              </svg>
            </button>
          )}

          <div className="pointer-events-none absolute inset-0 flex items-center justify-center p-4 sm:p-16">
            <div className="pointer-events-auto h-full w-full max-h-full max-w-full select-none">
              <ProductImageView
                key={`lb-${activeImage.url}`}
                src={activeImage.url}
                alt={alt}
                fit="contain"
                tone="dark"
              />
            </div>
          </div>

          {count > 1 && (
            <button
              type="button"
              onClick={goNext}
              aria-label={t('gallery.nextImage')}
              className="absolute right-2 top-1/2 z-10 -translate-y-1/2 rounded-full bg-white/10 p-2 text-white transition hover:bg-white/20 sm:right-4"
            >
              <svg xmlns="http://www.w3.org/2000/svg" className="h-7 w-7" viewBox="0 0 20 20" fill="currentColor" aria-hidden="true">
                <path fillRule="evenodd" d="M7.293 14.707a1 1 0 010-1.414L10.586 10 7.293 6.707a1 1 0 011.414-1.414l4 4a1 1 0 010 1.414l-4 4a1 1 0 01-1.414 0z" clipRule="evenodd" />
              </svg>
            </button>
          )}

          {count > 1 && (
            <div className="absolute bottom-4 left-1/2 z-10 -translate-x-1/2 rounded-full bg-white/10 px-3 py-1 text-sm text-white">
              {t('gallery.counter', { current: activeIndex + 1, total: count })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}