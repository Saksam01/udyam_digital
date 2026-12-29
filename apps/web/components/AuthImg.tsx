"use client";
import { useEffect, useRef, useState } from "react";
import { loadImage } from "@/lib/api";

/** An image only a signed-in reviewer may see. Fetched once it is near the screen. */
export function AuthImg({ src, token, alt, className = "", onFail }: { src: string; token: string; alt: string; className?: string; onFail?: () => void }) {
  const [url, setUrl] = useState<string | null>(null);
  const holder = useRef<HTMLSpanElement | null>(null);
  const fail = useRef(onFail);
  fail.current = onFail;

  useEffect(() => {
    const stop = new AbortController();
    let made: string | null = null;
    setUrl(null);
    const load = () =>
      loadImage(src, token, stop.signal)
        .then((u) => {
          if (stop.signal.aborted) return URL.revokeObjectURL(u);
          made = u;
          setUrl(u);
        })
        .catch(() => {
          if (!stop.signal.aborted) fail.current?.();
        });
    const seen = new IntersectionObserver(
      (entries) => {
        if (!entries.some((e) => e.isIntersecting)) return;
        seen.disconnect();
        load();
      },
      { rootMargin: "300px" },
    );
    if (holder.current) seen.observe(holder.current);
    return () => {
      seen.disconnect();
      stop.abort();
      if (made) URL.revokeObjectURL(made);
    };
  }, [src, token]);

  if (!url) return <span ref={holder} role="img" aria-label={alt} className={`block aspect-[3/4] ${className}`} />;
  // eslint-disable-next-line @next/next/no-img-element
  return <img src={url} alt={alt} className={className} />;
}
