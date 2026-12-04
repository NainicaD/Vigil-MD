/**
 * The Vigil MD logo: a shield with a cross, and a dot sending a signal. Inline SVG (no image
 * file), drawn in the source image's own coordinates. Colours come from CSS variables
 * (styles.css, --logo-*), so the shield stays readable in dark mode. Decorative: the words
 * "Vigil MD" next to it carry the name.
 */
export function Logo({ size = 34 }: { size?: number }) {
  return (
    <svg
      className="logo"
      width={size}
      height={size}
      viewBox="300 200 560 580"
      aria-hidden="true"
      focusable="false"
    >
      <path
        className="logo-shield"
        d="M512 284C470 316 400 345 318 353V520C318 640 410 720 512 768C614 720 706 640 706 520V353C624 345 554 316 512 284Z"
      />
      <path
        className="logo-line"
        d="M512 318C475 344 415 370 346 378V520C346 625 425 695 512 735C599 695 678 625 678 520V378C609 370 549 344 512 318Z"
      />
      <path className="logo-cross" d="M482 424H542V488H606V548H542V612H482V548H418V488H482Z" />
      <path className="logo-waves" d="M676 280A92 92 0 0 1 768 372M676 230A142 142 0 0 1 818 372" />
      <circle className="logo-gap" cx="678" cy="371" r="66" />
      <circle className="logo-dot" cx="678" cy="371" r="52" />
    </svg>
  );
}
