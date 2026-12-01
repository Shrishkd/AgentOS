import { useId } from "react";

/** The AgentOS mark: a core that three agents orbit, on an indigo-to-violet tile. */
export function Logo({ size = 32, title }: { size?: number; title?: string }) {
  const id = useId().replace(/:/g, "");
  const fill = "logo-fill-" + id,
    shine = "logo-shine-" + id;
  return (
    <svg
      className="logo"
      width={size}
      height={size}
      viewBox="0 0 32 32"
      role={title ? "img" : undefined}
      aria-label={title}
      aria-hidden={title ? undefined : true}
    >
      <defs>
        <linearGradient id={fill} x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">
          <stop offset="0" stopColor="#5b5bf0" />
          <stop offset="0.55" stopColor="#7c4dff" />
          <stop offset="1" stopColor="#b14cf0" />
        </linearGradient>
        <radialGradient id={shine} cx="0.25" cy="0.15" r="0.9">
          <stop offset="0" stopColor="#fff" stopOpacity="0.28" />
          <stop offset="0.6" stopColor="#fff" stopOpacity="0" />
        </radialGradient>
      </defs>
      <rect width="32" height="32" rx="9" fill={`url(#${fill})`} />
      <rect width="32" height="32" rx="9" fill={`url(#${shine})`} />
      <circle cx="16" cy="16.6" r="8.6" fill="none" stroke="#fff" strokeOpacity="0.32" strokeWidth="1.4" />
      <g stroke="#fff" strokeOpacity="0.85" strokeWidth="1.6" strokeLinecap="round">
        <path d="M16 13.2V9.4M18.9 18.3l3.3 1.9M13.1 18.3l-3.3 1.9" />
      </g>
      <g fill="#fff">
        <circle cx="16" cy="8" r="2.5" />
        <circle cx="23.45" cy="20.9" r="2.5" />
        <circle cx="8.55" cy="20.9" r="2.5" />
        <circle cx="16" cy="16.6" r="3.7" />
      </g>
      <circle cx="16" cy="16.6" r="1.5" fill="#6d4ff5" />
    </svg>
  );
}

/** The mark with the product name beside it. */
export function Wordmark({ size = 30 }: { size?: number }) {
  return (
    <span className="wordmark">
      <Logo size={size} />
      <span className="wordmark-text">
        Agent<span>OS</span>
      </span>
    </span>
  );
}
