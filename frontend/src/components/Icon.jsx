// Iconos de trazo de la app. Siempre decorativos: el texto de al lado dice lo mismo.
const PATHS = {
  check: "M5 12.5l4.5 4.5L19 7.5",
  up: "M12 19V5M6 11l6-6 6 6",
  offline: "M4 4l16 16M5 12a10 10 0 013.5-2.3M19 12a10 10 0 00-6-2.9M8.5 15.5a5 5 0 017 0M12 19h.01",
  alert: "M12 8v5M12 16.5h.01M12 3.5l9 16H3z",
  back: "M15 5l-7 7 7 7",
  next: "M9 5l7 7-7 7",
  camera: "M3 8h4l2-3h6l2 3h4v12H3zM15.5 13.5a3.5 3.5 0 11-7 0 3.5 3.5 0 017 0z",
};

export default function Icon({ name, className = "size-5" }) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`shrink-0 ${className}`}
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
